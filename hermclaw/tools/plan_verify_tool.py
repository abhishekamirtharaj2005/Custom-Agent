"""PlanVerifyTool: expose Plan -> Edit -> Verify -> Auto-Rollback coding loops to the agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from hermclaw.brain.plan_verify import PlanVerifyEngine, PlanVerifyRun
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec
from hermclaw.tools.worktree import WorktreeManager


def _format_run_summary(run: PlanVerifyRun) -> str:
    lines = [
        f"📋 **Plan `{run.plan_id}`** [{run.status.upper()}] — Workspace: `{run.workspace}`",
        f"Goal: {run.goal}",
        "Steps:",
    ]
    for s in run.steps:
        mark = {"verified": "✅", "failed": "❌", "rolled_back": "↩️", "in_progress": "⏳"}.get(s.status, "•")
        lines.append(f"  {mark} {s.index}. [{s.status}] {s.description}")

    if run.latest_verification is not None:
        v = run.latest_verification
        lines.append(f"Verification: {'PASSED ✅' if v.passed else 'FAILED ❌'} ({len(v.files_checked)} file(s) checked)")
        if v.lsp_diagnostics:
            lines.append("Diagnostics:\n" + "\n".join(v.lsp_diagnostics[:5]))
        if v.test_command:
            lines.append(f"Test `{v.test_command}` exit={v.test_returncode}:\n{v.test_output[:1200]}")
        if v.diff_stat:
            lines.append(f"Diff Stat:\n{v.diff_stat}")
    if run.rolled_back:
        lines.append("↩️ Workspace automatically rolled back to pre-plan checkpoint.")
    return "\n".join(lines)


class PlanVerifyTool(ToolABC):
    """Structured coding workflow tool: plan, checkpoint, LSP+test verify, and auto-rollback."""

    def __init__(
        self,
        engine: Optional[PlanVerifyEngine] = None,
        default_workspace: Optional[str] = None,
        agent_executor: Optional[Callable[..., Awaitable[str]]] = None,
        worktree_manager: Optional[WorktreeManager] = None,
        transport: Optional[Any] = None,
        context_manager: Optional[Any] = None,
        tool_dispatcher: Optional[Any] = None,
    ) -> None:
        self.engine = engine or PlanVerifyEngine()
        self._default_workspace = default_workspace or "."
        self._agent_executor = agent_executor
        self._worktree_manager = worktree_manager
        self._transport = transport
        self._context_manager = context_manager
        self._tool_dispatcher = tool_dispatcher

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="plan_verify",
            description=(
                "Plan -> Edit -> Verify -> Rollback coding loop. Actions: "
                "plan (create multi-step plan + baseline checkpoint), "
                "checkpoint (snapshot workspace before edits), "
                "verify (run LSP diagnostics + test_command on changed files), "
                "execute (run full autonomous plan-edit-verify loop with retries & auto-rollback, optional isolate_worktree), "
                "rollback (restore workspace to checkpoint), "
                "status (inspect latest plan & verification)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["plan", "checkpoint", "verify", "execute", "rollback", "status"],
                    },
                    "goal": {"type": "string", "description": "Coding objective for plan or execute."},
                    "steps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional explicit step descriptions.",
                    },
                    "workspace": {"type": "string", "description": "Target repo/workspace directory path."},
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Specific files to run LSP diagnostics on (defaults to changed files).",
                    },
                    "test_command": {"type": "string", "description": "Verification command (e.g. 'pytest -q')."},
                    "plan_id": {"type": "string", "description": "Plan ID to inspect, verify, or rollback."},
                    "max_retries": {"type": "integer", "description": "Auto-fix retries on verification failure (default 2)."},
                    "auto_rollback": {"type": "boolean", "description": "Rollback workspace on persistent failure (default true)."},
                    "isolate_worktree": {"type": "boolean", "description": "Execute plan inside an isolated git worktree (default false)."},
                    "auto_merge": {"type": "boolean", "description": "When isolate_worktree=true and verified, merge branch back into repo (default true)."},
                },
                "required": ["action"],
            },
            requires_approval_gate=True,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args.get("action", "status")
        ws = args.get("workspace") or self._default_workspace
        plan_id = args.get("plan_id")

        if action == "plan":
            goal = (args.get("goal") or "").strip()
            if not goal:
                return ToolResult(ok=False, output="", error="'goal' is required for action='plan'.")
            run = await self.engine.create_plan(
                goal=goal,
                workspace=ws,
                steps=args.get("steps"),
                transport=self._transport,
                context_manager=self._context_manager,
            )
            return ToolResult(ok=True, output=_format_run_summary(run), metadata={"plan_id": run.plan_id})

        if action == "checkpoint":
            chk = self.engine.capture_checkpoint(ws)
            run = await self.engine.create_plan(
                goal=args.get("goal") or "Manual checkpoint",
                workspace=ws,
                steps=["Manual edits"],
            )
            run.checkpoint = chk
            return ToolResult(
                ok=True,
                output=f"📍 Checkpoint `{run.plan_id}` captured for `{chk.workspace}` (git={chk.is_git}, head={chk.head_sha[:8] if chk.head_sha else 'none'}).",
                metadata={"plan_id": run.plan_id},
            )

        if action == "verify":
            run = self.engine.get_run(plan_id)
            target_ws = run.workspace if run else Path(ws).resolve()
            cmd_runner = None
            lsp_runner = None
            if self._tool_dispatcher is not None:
                if "shell" in getattr(self._tool_dispatcher, "_tools", {}):
                    async def _disp_cmd(cmd: str, cwd: str):
                        return await self._tool_dispatcher.dispatch("shell", {"command": cmd})
                    cmd_runner = _disp_cmd
                if "lsp" in getattr(self._tool_dispatcher, "_tools", {}):
                    async def _disp_lsp(fp: str):
                        return await self._tool_dispatcher.dispatch("lsp", {"action": "diagnostics", "file_path": fp})
                    lsp_runner = _disp_lsp
            report = await self.engine.verify_workspace(
                workspace=target_ws,
                files=args.get("files"),
                test_command=args.get("test_command"),
                checkpoint=run.checkpoint if run else None,
                cmd_runner=cmd_runner,
                lsp_runner=lsp_runner,
            )
            if run is not None:
                run.latest_verification = report
                run.status = "verified" if report.passed else "failed"
            summary = [f"Verification: {'PASSED ✅' if report.passed else 'FAILED ❌'}"]
            summary.append(f"Files checked: {', '.join(report.files_checked) or '(none)'}")
            if report.lsp_diagnostics:
                summary.append("LSP Diagnostics:\n" + "\n".join(report.lsp_diagnostics))
            if report.test_command:
                summary.append(f"Test `{report.test_command}` (exit={report.test_returncode}):\n{report.test_output}")
            return ToolResult(
                ok=report.passed,
                output="\n".join(summary),
                error=None if report.passed else ("Verification checks failed; inspect output above."),
                metadata={"passed": report.passed, "files_checked": report.files_checked},
            )

        if action == "rollback":
            run = self.engine.get_run(plan_id)
            if run is None:
                return ToolResult(ok=False, output="", error="No active plan checkpoint found to rollback.")
            restored = self.engine.rollback(run.checkpoint)
            run.rolled_back = True
            run.status = "rolled_back"
            return ToolResult(
                ok=True,
                output=f"↩️ Rolled back `{run.plan_id}`: {', '.join(restored) or 'workspace already clean'}.",
                metadata={"plan_id": run.plan_id, "restored": restored},
            )

        if action == "status":
            run = self.engine.get_run(plan_id)
            if run is None:
                return ToolResult(ok=True, output="No plan_verify runs recorded yet.")
            return ToolResult(ok=True, output=_format_run_summary(run), metadata={"plan_id": run.plan_id, "status": run.status})

        if action == "execute":
            goal = (args.get("goal") or "").strip()
            if not goal:
                return ToolResult(ok=False, output="", error="'goal' is required for action='execute'.")
            if self._agent_executor is None:
                return ToolResult(ok=False, output="", error="agent_executor is not configured for PlanVerifyTool.")

            isolate = bool(args.get("isolate_worktree", False))
            wt_mgr = self._worktree_manager or WorktreeManager()
            wt_session = None
            target_ws = ws

            if isolate:
                try:
                    wt_session = wt_mgr.create(ws)
                    target_ws = str(wt_session.worktree_path)
                except Exception as exc:
                    return ToolResult(ok=False, output="", error=f"Worktree isolation setup failed: {exc}")

            try:
                run = await self.engine.create_plan(
                    goal=goal,
                    workspace=target_ws,
                    steps=args.get("steps"),
                    transport=self._transport,
                    context_manager=self._context_manager,
                )

                async def _exec(step_prompt: str) -> str:
                    if wt_session is not None:
                        return await self._agent_executor(step_prompt, working_dir=str(wt_session.worktree_path))
                    return await self._agent_executor(step_prompt, working_dir=str(run.workspace))

                cmd_runner = None
                lsp_runner = None
                if self._tool_dispatcher is not None:
                    if "shell" in getattr(self._tool_dispatcher, "_tools", {}):
                        async def _disp_exec_cmd(cmd: str, cwd: str):
                            return await self._tool_dispatcher.dispatch("shell", {"command": cmd})
                        cmd_runner = _disp_exec_cmd
                    if "lsp" in getattr(self._tool_dispatcher, "_tools", {}):
                        async def _disp_exec_lsp(fp: str):
                            return await self._tool_dispatcher.dispatch("lsp", {"action": "diagnostics", "file_path": fp})
                        lsp_runner = _disp_exec_lsp

                await self.engine.execute_and_verify(
                    run=run,
                    agent_executor=_exec,
                    test_command=args.get("test_command"),
                    max_retries=int(args.get("max_retries", 2)),
                    auto_rollback=bool(args.get("auto_rollback", True)),
                    files=args.get("files"),
                    cmd_runner=cmd_runner,
                    lsp_runner=lsp_runner,
                    context_manager=self._context_manager,
                )

                out = _format_run_summary(run)
                if wt_session is not None:
                    if run.status == "verified" and args.get("auto_merge", True):
                        merge_res = wt_mgr.merge_back(wt_session, commit_message=f"plan_verify({run.plan_id}): {goal[:60]}")
                        out += f"\n\n🌿 Worktree Merge: {merge_res.message}"
                        if not merge_res.ok:
                            return ToolResult(ok=False, output=out, error=merge_res.message, metadata={"plan_id": run.plan_id})
                    elif run.status != "verified":
                        wt_mgr.remove(wt_session, delete_branch=True)
                        out += "\n🗑️ Isolated worktree discarded cleanly after verification failure."

                return ToolResult(
                    ok=(run.status == "verified"),
                    output=out,
                    error=None if run.status == "verified" else f"Plan/Verify run ended with status={run.status}.",
                    metadata={"plan_id": run.plan_id, "status": run.status, "rolled_back": run.rolled_back},
                )
            except Exception as exc:
                if wt_session is not None:
                    wt_mgr.remove(wt_session, delete_branch=True)
                return ToolResult(ok=False, output="", error=f"Plan/Verify execution error: {exc}")

        return ToolResult(ok=False, output="", error=f"Unknown plan_verify action: {action}")
