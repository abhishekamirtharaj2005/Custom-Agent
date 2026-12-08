"""Multi-agent delegation & swarm orchestration system.

Supports:
- Background sub-agent spawning (`spawn`, `status`, `list`, `collect`, `wait`, `cancel`)
- Isolated git worktrees (`isolate_worktree=True`, `diff`, `merge`, `discard`)
- Multi-specialist swarm orchestration (`roles`, `swarm` in `pipeline` | `parallel` | `debate` modes)
- Parallel shard fan-out & synthesis (`map_reduce`) with per-shard git worktree isolation
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import time
import uuid
from typing import Any, Optional

import structlog

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec
from hermclaw.tools.worktree import WorktreeManager

logger = structlog.get_logger(__name__)


@dataclasses.dataclass
class SubagentTask:
    id: str
    prompt: str
    status: str  # "running", "completed", "failed", "cancelled"
    result: Optional[str] = None
    error: Optional[str] = None
    started_at: float = 0.0
    completed_at: float = 0.0
    worktree_path: Optional[str] = None
    branch_name: Optional[str] = None
    repo_root: Optional[str] = None


class SubagentRegistry:
    """Tracks running and completed sub-agent tasks."""

    def __init__(self) -> None:
        self._tasks: dict[str, SubagentTask] = {}
        self._running: dict[str, asyncio.Task] = {}

    def register(self, task: SubagentTask) -> None:
        self._tasks[task.id] = task

    def get(self, task_id: str) -> Optional[SubagentTask]:
        return self._tasks.get(task_id)

    def all_tasks(self) -> list[SubagentTask]:
        return list(self._tasks.values())

    def running_count(self) -> int:
        return sum(1 for t in self._tasks.values() if t.status == "running")


_registry = SubagentRegistry()


def _parse_list_arg(raw: Any) -> list[Any]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                pass
        sep = "\n" if "\n" in stripped else ","
        return [item.strip() for item in stripped.split(sep) if item.strip()]
    return [raw]


class DelegateTool(ToolABC):
    """Delegate tasks to parallel sub-agents or multi-specialist swarms."""

    def __init__(
        self,
        agent_factory=None,
        worktree_manager: Optional[WorktreeManager] = None,
        default_repo_path: Optional[str] = None,
    ) -> None:
        self._agent_factory = agent_factory
        self._worktree_manager = worktree_manager or WorktreeManager()
        self._default_repo_path = default_repo_path or "."

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="delegate",
            description=(
                "Delegate tasks to parallel sub-agents or an autonomous multi-agent swarm, "
                "optionally isolated inside dedicated git worktrees. Actions: "
                "swarm (modes: pipeline, parallel, debate), map_reduce (parallel subtasks with optional per-shard worktrees), "
                "roles (list swarm personas), spawn (background sub-agent), wait (await spawned tasks), "
                "cancel (stop a running task), status, list, collect, diff, merge, discard."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "swarm",
                            "map_reduce",
                            "roles",
                            "spawn",
                            "wait",
                            "cancel",
                            "status",
                            "list",
                            "collect",
                            "diff",
                            "merge",
                            "discard",
                        ],
                        "description": "Delegation or worktree management action.",
                    },
                    "prompt": {"type": "string", "description": "Task prompt or overall goal."},
                    "mode": {
                        "type": "string",
                        "enum": ["pipeline", "parallel", "debate"],
                        "description": "Swarm execution mode for action='swarm' (default: pipeline).",
                    },
                    "roles": {
                        "type": "string",
                        "description": "Comma-separated specialist roles (e.g. 'researcher,coder,reviewer').",
                    },
                    "subtasks": {
                        "type": ["array", "string"],
                        "description": "List or JSON/newline array of subtasks for parallel swarm or map_reduce.",
                    },
                    "rounds": {"type": "integer", "description": "Debate rounds (default 2, max 4) for mode='debate'."},
                    "max_concurrent": {"type": "integer", "description": "Max concurrent workers (default 4)."},
                    "task_id": {"type": "string", "description": "Task ID to check, collect, cancel, diff, merge, or discard."},
                    "task_ids": {
                        "type": ["array", "string"],
                        "description": "Task IDs for action='wait' (defaults to all running tasks if omitted).",
                    },
                    "timeout_s": {"type": "number", "description": "Timeout in seconds for action='wait' (default 60)."},
                    "isolate_worktree": {"type": "boolean", "description": "Create isolated git worktree(s). Default false."},
                    "repo_path": {"type": "string", "description": "Git repository path for worktree isolation."},
                    "auto_merge": {"type": "boolean", "description": "Automatically merge worktree changes back on completion."},
                    "discard_worktree": {"type": "boolean", "description": "Also delete worktree on cancel (default false)."},
                    "commit_message": {"type": "string", "description": "Commit/merge message when merging a worktree."},
                },
                "required": ["action"],
            },
        )

    def _wrap_executor_with_working_dir(self, working_dir: Optional[str]):
        executor = self._agent_factory
        if executor is None or working_dir is None:
            return executor
        orig_exec = executor
        supports_wd = "working_dir" in inspect.signature(orig_exec).parameters

        async def _wt_exec(role_prompt: str, preferred_tools: list[str]) -> str:
            if supports_wd:
                return await orig_exec(role_prompt, preferred_tools, working_dir=working_dir)
            return await orig_exec(role_prompt, preferred_tools)

        return _wt_exec

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args.get("action", "")

        if action == "roles":
            from hermclaw.brain.swarm import SwarmOrchestrator
            orch = SwarmOrchestrator()
            roles = orch.list_roles()
            lines = ["🤖 **Available Multi-Agent Swarm Personas**:"]
            for r in roles:
                lines.append(f"  • **{r['role'].upper()}** ({r['title']})")
                lines.append(f"    {r['description']}")
                lines.append(f"    Preferred Tools: {', '.join(r['preferred_tools'])}")
            return ToolResult(ok=True, output="\n".join(lines), metadata={"roles": roles})

        elif action in ("swarm", "map_reduce"):
            return await self._handle_swarm_or_map_reduce(action, args)

        elif action == "spawn":
            return await self._handle_spawn(args)

        elif action == "wait":
            return await self._handle_wait(args)

        elif action == "cancel":
            return self._handle_cancel(args)

        elif action == "status":
            task_id = args.get("task_id", "")
            if not task_id:
                return ToolResult(ok=False, output="", error="'task_id' required for status.")
            task = _registry.get(task_id)
            if not task:
                return ToolResult(ok=False, output="", error=f"Task {task_id} not found.")
            elapsed = (task.completed_at or time.time()) - task.started_at
            return ToolResult(
                ok=True,
                output=f"Task {task.id}: {task.status} ({elapsed:.1f}s)\n"
                       f"Prompt: {task.prompt[:100]}\n"
                       f"Result: {(task.result or task.error or 'pending')[:200]}",
            )

        elif action == "list":
            tasks = _registry.all_tasks()
            if not tasks:
                return ToolResult(ok=True, output="No delegated tasks yet.")
            lines = ["Delegated Tasks:"]
            for t in tasks:
                elapsed = (t.completed_at or time.time()) - t.started_at
                lines.append(f"  [{t.id}] {t.status} ({elapsed:.1f}s) - {t.prompt[:60]}")
            return ToolResult(ok=True, output="\n".join(lines))

        elif action == "collect":
            task_id = args.get("task_id", "")
            if not task_id:
                return ToolResult(ok=False, output="", error="'task_id' required for collect.")
            task = _registry.get(task_id)
            if not task:
                return ToolResult(ok=False, output="", error=f"Task {task_id} not found.")
            if task.status == "running":
                return ToolResult(ok=True, output=f"Task {task_id} is still running. Check back later.")
            if task.status in ("failed", "cancelled"):
                return ToolResult(ok=False, output="", error=f"Task {task.status}: {task.error or task.status}")
            return ToolResult(ok=True, output=task.result or "")

        elif action == "diff":
            task_id = args.get("task_id", "")
            session = self._worktree_manager.get(task_id) if task_id else None
            if session is None:
                return ToolResult(ok=False, output="", error=f"No active worktree session for task '{task_id}'.")
            changed, diff_text = self._worktree_manager.status_and_diff(session)
            header = f"Worktree `{session.branch_name}` ({len(changed)} changed file(s)): {', '.join(changed) or '(clean)'}"
            return ToolResult(ok=True, output=f"{header}\n\n{diff_text[:6000]}" if diff_text else header, metadata={"changed_files": changed})

        elif action == "merge":
            task_id = args.get("task_id", "")
            session = self._worktree_manager.get(task_id) if task_id else None
            if session is None:
                return ToolResult(ok=False, output="", error=f"No active worktree session for task '{task_id}'.")
            merge_res = self._worktree_manager.merge_back(
                session,
                commit_message=args.get("commit_message"),
                cleanup=True,
            )
            if not merge_res.ok:
                return ToolResult(ok=False, output=merge_res.message, error=merge_res.message, metadata={"conflicts": merge_res.conflicts})
            return ToolResult(ok=True, output=merge_res.message, metadata={"commit_sha": merge_res.commit_sha, "merged": merge_res.merged})

        elif action == "discard":
            task_id = args.get("task_id", "")
            session = self._worktree_manager.get(task_id) if task_id else None
            if session is None:
                return ToolResult(ok=False, output="", error=f"No active worktree session for task '{task_id}'.")
            self._worktree_manager.remove(session, delete_branch=True)
            return ToolResult(ok=True, output=f"🗑️ Discarded worktree & branch `{session.branch_name}` for task `{task_id}`.")

        else:
            return ToolResult(ok=False, output="", error=f"Unknown action: {action}")

    async def _handle_swarm_or_map_reduce(self, action: str, args: dict[str, Any]) -> ToolResult:
        from hermclaw.brain.swarm import SwarmOrchestrator

        prompt = str(args.get("prompt") or "").strip()
        raw_subtasks = _parse_list_arg(args.get("subtasks"))
        if not prompt and not raw_subtasks:
            return ToolResult(ok=False, output="", error=f"'prompt' or 'subtasks' required for {action}.")
        if not prompt:
            prompt = f"Execute {len(raw_subtasks)} parallel subtasks and synthesize."

        roles_arg = str(args.get("roles") or "")
        default_roles = ["coder"] if action == "map_reduce" else ["researcher", "coder", "reviewer"]
        roles_list = [r.strip().lower() for r in roles_arg.split(",") if r.strip()] or default_roles
        mode = "parallel" if action == "map_reduce" else str(args.get("mode") or "pipeline").strip().lower()
        isolate = bool(args.get("isolate_worktree", False))
        repo_path = args.get("repo_path") or self._default_repo_path
        auto_merge = bool(args.get("auto_merge", False))
        max_concurrent = max(1, int(args.get("max_concurrent") or 4))

        # Per-shard worktrees when running parallel shards with isolate_worktree=True
        if mode == "parallel" and raw_subtasks and isolate:
            return await self._run_sharded_worktree_map_reduce(
                prompt=prompt,
                raw_subtasks=raw_subtasks,
                roles_list=roles_list,
                repo_path=repo_path,
                max_concurrent=max_concurrent,
            )

        wt_session = None
        if isolate:
            try:
                wt_id = uuid.uuid4().hex[:8]
                wt_session = self._worktree_manager.create(repo_path, task_id=wt_id)
            except Exception as exc:
                return ToolResult(ok=False, output="", error=f"Worktree setup failed for {action}: {exc}")

        executor = self._wrap_executor_with_working_dir(str(wt_session.worktree_path) if wt_session else None)
        orch = SwarmOrchestrator(agent_executor=executor)

        if mode == "parallel":
            result = await orch.execute_parallel_swarm(
                task=prompt,
                roles=roles_list,
                subtasks=raw_subtasks or None,
                max_concurrent=max_concurrent,
            )
            header = f"⚡ **Parallel Swarm Completed** ({result['total_duration_seconds']}s)"
        elif mode == "debate":
            rounds = int(args.get("rounds") or 2)
            result = await orch.execute_debate_swarm(
                task=prompt,
                roles=roles_list,
                rounds=rounds,
                max_concurrent=max_concurrent,
            )
            header = f"⚖️ **Debate & Consensus Swarm Completed** ({result['rounds']} rounds, {result['total_duration_seconds']}s)"
        else:
            result = await orch.execute_swarm_pipeline(task=prompt, roles=roles_list)
            header = f"🐝 **Multi-Agent Swarm Pipeline Completed** ({result['total_duration_seconds']}s)"

        if wt_session is not None:
            result["worktree_task_id"] = wt_session.task_id
            result["worktree_path"] = str(wt_session.worktree_path)
            result["branch_name"] = wt_session.branch_name
            _registry.register(
                SubagentTask(
                    id=wt_session.task_id,
                    prompt=prompt,
                    status="completed",
                    result=result["final_synthesis"],
                    started_at=time.time(),
                    completed_at=time.time(),
                    worktree_path=str(wt_session.worktree_path),
                    branch_name=wt_session.branch_name,
                    repo_root=str(wt_session.repo_root),
                )
            )

        lines = [
            header,
            f"Roles: {' ➔ '.join(result['roles_executed'])}",
            "",
        ]
        for step in result["steps"]:
            lines.append(f"### {step['title']} ({step['duration_seconds']}s)")
            lines.append(f"{step['output']}")
            lines.append("")

        lines.append("### 🏁 Final Synthesis")
        lines.append(result["final_synthesis"])

        if wt_session is not None:
            if auto_merge:
                merge_res = self._worktree_manager.merge_back(
                    wt_session, commit_message=args.get("commit_message") or f"swarm({wt_session.task_id}): {prompt[:50]}"
                )
                lines.append(f"\n🌿 **Worktree Merge**: {merge_res.message}")
                if not merge_res.ok:
                    return ToolResult(ok=False, output="\n".join(lines), error=merge_res.message, metadata=result)
            else:
                changed, _ = self._worktree_manager.status_and_diff(wt_session)
                lines.append(
                    f"\n🌿 **Isolated Worktree**: task `{wt_session.task_id}` (`{wt_session.branch_name}`) "
                    f"at `{wt_session.worktree_path}` ({len(changed)} changed file(s)). "
                    f"Use delegate action='diff' or 'merge' with task_id='{wt_session.task_id}'."
                )

        return ToolResult(ok=True, output="\n".join(lines), metadata=result)

    async def _run_sharded_worktree_map_reduce(
        self,
        *,
        prompt: str,
        raw_subtasks: list[Any],
        roles_list: list[str],
        repo_path: str,
        max_concurrent: int,
    ) -> ToolResult:
        from hermclaw.brain.swarm import SwarmOrchestrator

        batch_id = uuid.uuid4().hex[:6]
        shard_specs: list[dict[str, Any]] = []
        created_sessions: list[tuple[str, Any]] = []

        try:
            for idx, item in enumerate(raw_subtasks, 1):
                shard_tid = f"{batch_id}_s{idx}"
                wt = self._worktree_manager.create(repo_path, task_id=shard_tid)
                created_sessions.append((shard_tid, wt))
                if isinstance(item, dict):
                    spec = dict(item)
                else:
                    spec = {"prompt": str(item)}
                spec.setdefault("role", roles_list[0] if roles_list else "coder")
                spec["working_dir"] = str(wt.worktree_path)
                spec["worktree_task_id"] = shard_tid
                spec["branch_name"] = wt.branch_name
                shard_specs.append(spec)
        except Exception as exc:
            for _, wt in created_sessions:
                self._worktree_manager.remove(wt, delete_branch=True)
            return ToolResult(ok=False, output="", error=f"Shard worktree creation failed: {exc}")

        orch = SwarmOrchestrator(agent_executor=self._agent_factory)
        result = await orch.execute_parallel_swarm(
            task=prompt,
            roles=roles_list,
            subtasks=shard_specs,
            synthesize=True,
            max_concurrent=max_concurrent,
        )

        worktrees_summary: list[dict[str, Any]] = []
        for idx, (shard_tid, wt) in enumerate(created_sessions):
            changed, _ = self._worktree_manager.status_and_diff(wt)
            shard_step = result["steps"][idx] if idx < len(result["steps"]) else {}
            shard_out = str(shard_step.get("output") or "")
            _registry.register(
                SubagentTask(
                    id=shard_tid,
                    prompt=str(shard_specs[idx].get("prompt") or prompt),
                    status="completed" if shard_step.get("ok", True) else "failed",
                    result=shard_out,
                    started_at=time.time(),
                    completed_at=time.time(),
                    worktree_path=str(wt.worktree_path),
                    branch_name=wt.branch_name,
                    repo_root=str(wt.repo_root),
                )
            )
            worktrees_summary.append({
                "task_id": shard_tid,
                "branch": wt.branch_name,
                "worktree_path": str(wt.worktree_path),
                "changed_files": changed,
            })

        result["shard_worktrees"] = worktrees_summary
        lines = [
            f"🌿⚡ **Parallel Worktree Map-Reduce Completed** ({len(created_sessions)} shards, {result['total_duration_seconds']}s)",
            "",
        ]
        for ws in worktrees_summary:
            lines.append(
                f"  • Shard `{ws['task_id']}` (`{ws['branch']}`): {len(ws['changed_files'])} changed file(s) "
                f"{', '.join(ws['changed_files']) if ws['changed_files'] else '(clean)'}"
            )
        lines.append("\n### 🏁 Final Synthesis")
        lines.append(result["final_synthesis"])
        lines.append("\nInspect or merge any shard via `delegate(action='diff'|'merge'|'discard', task_id='<id>')`.")

        return ToolResult(ok=True, output="\n".join(lines), metadata=result)

    async def _handle_spawn(self, args: dict[str, Any]) -> ToolResult:
        prompt = args.get("prompt", "")
        if not prompt:
            return ToolResult(ok=False, output="", error="'prompt' required for spawn.")

        task_id = uuid.uuid4().hex[:8]
        isolate = bool(args.get("isolate_worktree", False))
        repo_path = args.get("repo_path") or self._default_repo_path
        auto_merge = bool(args.get("auto_merge", False))
        wt_session = None

        if isolate:
            try:
                wt_session = self._worktree_manager.create(repo_path, task_id=task_id)
            except Exception as exc:
                return ToolResult(ok=False, output="", error=f"Worktree isolation failed: {exc}")

        task = SubagentTask(
            id=task_id,
            prompt=prompt,
            status="running",
            started_at=time.time(),
            worktree_path=str(wt_session.worktree_path) if wt_session else None,
            branch_name=wt_session.branch_name if wt_session else None,
            repo_root=str(wt_session.repo_root) if wt_session else None,
        )
        _registry.register(task)

        if self._agent_factory:
            supports_wd = "working_dir" in inspect.signature(self._agent_factory).parameters

            async def _run():
                try:
                    if wt_session is not None and supports_wd:
                        result = await self._agent_factory(prompt, working_dir=str(wt_session.worktree_path))
                    else:
                        result = await self._agent_factory(prompt)
                    if wt_session is not None and auto_merge:
                        merge_res = self._worktree_manager.merge_back(
                            wt_session,
                            commit_message=args.get("commit_message") or f"subagent({task_id}): {prompt[:50]}",
                        )
                        result = f"{result}\n\n[Worktree Merge]: {merge_res.message}"
                        if not merge_res.ok:
                            task.error = merge_res.message
                            task.status = "failed"
                            task.result = result
                            return
                    task.result = result
                    task.status = "completed"
                except asyncio.CancelledError:
                    task.status = "cancelled"
                    task.error = "Task cancelled."
                    raise
                except Exception as exc:
                    task.error = str(exc)
                    task.status = "failed"
                finally:
                    task.completed_at = time.time()
                    _registry._running.pop(task_id, None)

            _registry._running[task_id] = asyncio.create_task(_run())
        else:
            task.status = "completed"
            task.result = f"[Sub-agent would process: {prompt}] (agent_factory not configured)"
            task.completed_at = time.time()

        wt_note = f"\nWorktree: {wt_session.worktree_path} (branch: {wt_session.branch_name})" if wt_session else ""
        return ToolResult(
            ok=True,
            output=f"Spawned sub-agent task {task_id}: {prompt[:80]}...{wt_note}\n"
                   f"Running tasks: {_registry.running_count()}",
            metadata={"task_id": task_id, "worktree_path": task.worktree_path, "branch_name": task.branch_name},
        )

    async def _handle_wait(self, args: dict[str, Any]) -> ToolResult:
        requested = [str(tid) for tid in _parse_list_arg(args.get("task_ids"))]
        if not requested and args.get("task_id"):
            requested = [str(args["task_id"])]
        if not requested:
            requested = [t.id for t in _registry.all_tasks() if t.status == "running"]

        if not requested:
            return ToolResult(ok=True, output="No running sub-agent tasks to wait for.", metadata={"tasks": []})

        timeout_s = max(0.05, float(args.get("timeout_s") or 60.0))
        pending_asyncio = [
            _registry._running[tid]
            for tid in requested
            if tid in _registry._running and not _registry._running[tid].done()
        ]
        if pending_asyncio:
            await asyncio.wait(pending_asyncio, timeout=timeout_s)

        summaries: list[dict[str, Any]] = []
        lines = [f"Sub-agent Wait Summary ({len(requested)} task(s)):"]
        missing = []
        for tid in requested:
            task = _registry.get(tid)
            if task is None:
                missing.append(tid)
                continue
            summaries.append({
                "task_id": tid,
                "status": task.status,
                "result": task.result,
                "error": task.error,
                "worktree_path": task.worktree_path,
            })
            preview = (task.result or task.error or "still running")[:300]
            lines.append(f"  [{tid}] {task.status}: {preview}")

        if missing:
            return ToolResult(
                ok=False,
                output="\n".join(lines),
                error=f"Unknown task ID(s): {', '.join(missing)}",
                metadata={"tasks": summaries},
            )
        return ToolResult(ok=True, output="\n".join(lines), metadata={"tasks": summaries})

    def _handle_cancel(self, args: dict[str, Any]) -> ToolResult:
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            return ToolResult(ok=False, output="", error="'task_id' required for cancel.")
        task = _registry.get(task_id)
        if task is None:
            return ToolResult(ok=False, output="", error=f"Task {task_id} not found.")

        running = _registry._running.pop(task_id, None)
        if running is not None and not running.done():
            running.cancel()
        if task.status == "running":
            task.status = "cancelled"
            task.error = "Cancelled by user/agent."
            task.completed_at = time.time()

        wt_note = ""
        if bool(args.get("discard_worktree", False)):
            session = self._worktree_manager.get(task_id)
            if session is not None:
                self._worktree_manager.remove(session, delete_branch=True)
                wt_note = f" and discarded worktree `{session.branch_name}`"

        return ToolResult(
            ok=True,
            output=f"Cancelled task `{task_id}`{wt_note}.",
            metadata={"task_id": task_id, "status": task.status},
        )
