"""Plan / Edit / Verify / Auto-Rollback workflow engine for coding tasks.

Coordinates:
1. Pre-edit checkpointing (safe Git & non-Git snapshots preserving prior dirty state)
2. Structured multi-step planning synced into ContextManager.TaskState
3. Automated post-edit verification (LSPTool diagnostics + test/lint command)
4. Bounded self-correction retries and clean rollback on persistent failure
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import structlog

from hermclaw.tools.backends.local import run_local_command, scoped_env
from hermclaw.tools.lsp_tool import LSPTool
from hermclaw.tools.worktree import resolve_git_root

logger = structlog.get_logger(__name__)

_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}
_MAX_NON_GIT_SNAPSHOT_FILES = 500
_MAX_SNAPSHOT_BYTES = 512 * 1024


@dataclasses.dataclass
class WorkspaceCheckpoint:
    workspace: Path
    is_git: bool
    repo_root: Optional[Path] = None
    head_sha: Optional[str] = None
    preexisting_dirty: set[str] = dataclasses.field(default_factory=set)
    preexisting_untracked: set[str] = dataclasses.field(default_factory=set)
    file_snapshots: dict[str, bytes] = dataclasses.field(default_factory=dict)
    baseline_files: set[str] = dataclasses.field(default_factory=set)


@dataclasses.dataclass
class PlanStep:
    index: int
    description: str
    status: str = "pending"  # pending | in_progress | verified | failed | rolled_back
    attempts: int = 0
    notes: str = ""


@dataclasses.dataclass
class VerificationReport:
    passed: bool
    files_checked: list[str] = dataclasses.field(default_factory=list)
    lsp_diagnostics: list[str] = dataclasses.field(default_factory=list)
    test_command: Optional[str] = None
    test_returncode: Optional[int] = None
    test_output: str = ""
    diff_stat: str = ""


@dataclasses.dataclass
class PlanVerifyRun:
    plan_id: str
    goal: str
    workspace: Path
    steps: list[PlanStep]
    checkpoint: WorkspaceCheckpoint
    latest_verification: Optional[VerificationReport] = None
    rolled_back: bool = False
    status: str = "planned"  # planned | running | verified | failed | rolled_back


def _git_cmd(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def _extract_json_steps(raw_text: str) -> list[str]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
            return [str(s).strip() for s in parsed["steps"] if str(s).strip()]
        if isinstance(parsed, list):
            return [str(s).strip() for s in parsed if str(s).strip()]
    except Exception:
        pass
    steps: list[str] = []
    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        if len(s) > 2 and (s[0].isdigit() and s[1] in (".", ")")):
            steps.append(s[2:].strip())
        elif s.startswith(("- ", "* ")):
            steps.append(s[2:].strip())
    return steps


class PlanVerifyEngine:
    """Manages Plan -> Edit -> Verify -> Auto-Retry / Rollback runs."""

    def __init__(self) -> None:
        self._lsp = LSPTool()
        self._runs: dict[str, PlanVerifyRun] = {}
        self._latest_plan_id: Optional[str] = None

    def get_run(self, plan_id: Optional[str] = None) -> Optional[PlanVerifyRun]:
        pid = plan_id or self._latest_plan_id
        return self._runs.get(pid) if pid else None

    def list_runs(self) -> list[PlanVerifyRun]:
        return list(self._runs.values())

    def capture_checkpoint(self, workspace: Path | str) -> WorkspaceCheckpoint:
        ws = Path(os.path.expanduser(str(workspace))).resolve()
        repo_root = resolve_git_root(ws)
        if repo_root is not None:
            head_res = _git_cmd(["rev-parse", "HEAD"], repo_root)
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else None
            st = _git_cmd(["status", "--porcelain", "-uall"], repo_root)
            dirty: set[str] = set()
            untracked: set[str] = set()
            snapshots: dict[str, bytes] = {}
            for line in st.stdout.splitlines():
                if not line.strip():
                    continue
                code = line[:2]
                rel = line[3:].strip().strip('"')
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip().strip('"')
                if any(part in _SKIP_DIRS for part in Path(rel).parts):
                    continue
                if code == "??":
                    untracked.add(rel)
                else:
                    dirty.add(rel)
                    fp = repo_root / rel
                    if fp.is_file() and fp.stat().st_size <= _MAX_SNAPSHOT_BYTES:
                        snapshots[rel] = fp.read_bytes()
            return WorkspaceCheckpoint(
                workspace=ws,
                is_git=True,
                repo_root=repo_root,
                head_sha=head_sha,
                preexisting_dirty=dirty,
                preexisting_untracked=untracked,
                file_snapshots=snapshots,
            )

        # Non-git directory snapshot (bounded)
        snapshots = {}
        baseline: set[str] = set()
        for root, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for fn in files:
                fp = Path(root) / fn
                rel = fp.relative_to(ws).as_posix()
                baseline.add(rel)
                if len(snapshots) < _MAX_NON_GIT_SNAPSHOT_FILES and fp.stat().st_size <= _MAX_SNAPSHOT_BYTES:
                    snapshots[rel] = fp.read_bytes()
        return WorkspaceCheckpoint(
            workspace=ws,
            is_git=False,
            file_snapshots=snapshots,
            baseline_files=baseline,
        )

    def rollback(self, checkpoint: WorkspaceCheckpoint) -> list[str]:
        """Restore workspace changes made since `checkpoint` without clobbering pre-existing work."""
        restored: list[str] = []
        if checkpoint.is_git and checkpoint.repo_root is not None:
            root = checkpoint.repo_root
            st = _git_cmd(["status", "--porcelain", "-uall"], root)
            for line in st.stdout.splitlines():
                if not line.strip():
                    continue
                code = line[:2]
                rel = line[3:].strip().strip('"')
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip().strip('"')
                fp = root / rel
                if any(part in _SKIP_DIRS for part in Path(rel).parts):
                    if code == "??" and rel not in checkpoint.preexisting_untracked:
                        if fp.is_dir():
                            shutil.rmtree(fp, ignore_errors=True)
                        elif fp.is_file():
                            fp.unlink(missing_ok=True)
                    continue
                if code == "??":
                    if rel not in checkpoint.preexisting_untracked:
                        if fp.is_dir():
                            shutil.rmtree(fp, ignore_errors=True)
                        elif fp.exists():
                            fp.unlink()
                        restored.append(f"removed {rel}")
                elif rel in checkpoint.preexisting_dirty:
                    if rel in checkpoint.file_snapshots:
                        fp.parent.mkdir(parents=True, exist_ok=True)
                        fp.write_bytes(checkpoint.file_snapshots[rel])
                        restored.append(f"restored dirty {rel}")
                elif checkpoint.head_sha is not None:
                    # Check if staged or modified in working tree
                    _git_cmd(["reset", "HEAD", "--", rel], root)
                    chk = _git_cmd(["checkout", "HEAD", "--", rel], root)
                    if chk.returncode == 0:
                        restored.append(f"reverted {rel}")
                    elif rel not in checkpoint.preexisting_untracked:
                        if fp.is_dir():
                            shutil.rmtree(fp, ignore_errors=True)
                        elif fp.exists():
                            fp.unlink()
                        restored.append(f"removed {rel}")
            return restored

        # Non-git rollback
        ws = checkpoint.workspace
        for root, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for fn in files:
                fp = Path(root) / fn
                rel = fp.relative_to(ws).as_posix()
                if rel not in checkpoint.baseline_files:
                    fp.unlink()
                    restored.append(f"removed {rel}")
        for rel, content in checkpoint.file_snapshots.items():
            fp = ws / rel
            if not fp.exists() or fp.read_bytes() != content:
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(content)
                restored.append(f"restored {rel}")
        return restored

    async def create_plan(
        self,
        goal: str,
        workspace: Path | str,
        steps: Optional[list[str]] = None,
        transport: Optional[Any] = None,
        context_manager: Optional[Any] = None,
        session_id: Optional[str] = None,
    ) -> PlanVerifyRun:
        ws = Path(os.path.expanduser(str(workspace))).resolve()
        ws.mkdir(parents=True, exist_ok=True)

        step_descriptions: list[str] = []
        if steps:
            step_descriptions = [s.strip() for s in steps if s and s.strip()]
        elif transport is not None:
            try:
                prompt_msg = {
                    "role": "user",
                    "content": (
                        f"Break this coding goal into 2 to 6 concise implementation steps.\n"
                        f"Goal: {goal}\n"
                        f'Reply ONLY with JSON: {{"steps": ["step 1", "step 2", ...]}}'
                    ),
                }
                resp = await transport.send([prompt_msg], tools=[], system="Return concise JSON only.")
                step_descriptions = _extract_json_steps(resp.text)
            except Exception as exc:
                logger.debug("plan_verify.llm_plan_failed", error=str(exc))

        if not step_descriptions:
            # Parse explicit numbered lines in goal, otherwise create a single step
            parsed = _extract_json_steps(goal) if "\n" in goal else []
            step_descriptions = parsed or [f"Implement changes for: {goal}"]

        plan_steps = [PlanStep(index=i + 1, description=desc) for i, desc in enumerate(step_descriptions)]
        checkpoint = self.capture_checkpoint(ws)
        plan_id = uuid.uuid4().hex[:8]

        run = PlanVerifyRun(
            plan_id=plan_id,
            goal=goal,
            workspace=ws,
            steps=plan_steps,
            checkpoint=checkpoint,
        )
        self._runs[plan_id] = run
        self._latest_plan_id = plan_id

        if context_manager is not None and session_id:
            try:
                state = context_manager.get_task_state(session_id)
                state.goal = goal
                state.pending_tasks = [s.description for s in plan_steps]
                state.current_subtask = plan_steps[0].description if plan_steps else ""
                context_manager.save_task_state(state)
            except Exception as exc:
                logger.debug("plan_verify.task_state_sync_failed", error=str(exc))

        return run

    def _changed_files(self, ws: Path, checkpoint: Optional[WorkspaceCheckpoint] = None) -> list[Path]:
        repo_root = (checkpoint.repo_root if checkpoint else None) or resolve_git_root(ws)
        if repo_root is not None:
            st = _git_cmd(["status", "--porcelain", "-uall"], repo_root)
            out: list[Path] = []
            for line in st.stdout.splitlines():
                if not line.strip():
                    continue
                rel = line[3:].strip().strip('"')
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip().strip('"')
                if any(part in _SKIP_DIRS for part in Path(rel).parts):
                    continue
                if checkpoint and rel in checkpoint.preexisting_untracked:
                    continue
                fp = (repo_root / rel).resolve()
                if fp.is_file():
                    out.append(fp)
            return out

        out = []
        for root, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for fn in files:
                fp = Path(root) / fn
                rel = fp.relative_to(ws).as_posix()
                if checkpoint is None or rel not in checkpoint.file_snapshots or fp.read_bytes() != checkpoint.file_snapshots[rel]:
                    out.append(fp.resolve())
        return out

    async def verify_workspace(
        self,
        workspace: Path | str,
        files: Optional[list[str]] = None,
        test_command: Optional[str] = None,
        run_lsp: bool = True,
        checkpoint: Optional[WorkspaceCheckpoint] = None,
        cmd_runner: Optional[Callable[[str, str], Awaitable[Any]]] = None,
        lsp_runner: Optional[Callable[[str], Awaitable[Any]]] = None,
    ) -> VerificationReport:
        from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope
        from hermclaw.tools.base import check_dangerous_command

        ws = Path(os.path.expanduser(str(workspace))).resolve()
        target_files: list[Path] = []
        if files:
            for f in files:
                p = Path(f)
                fp = (ws / p).resolve() if not p.is_absolute() else p.resolve()
                try:
                    ensure_within_scope(fp, ws)
                except PathOutsideScopeError:
                    continue
                if fp.is_file():
                    target_files.append(fp)
        else:
            target_files = self._changed_files(ws, checkpoint=checkpoint)

        supported_exts = {
            ext
            for cfg in LSPTool.SERVER_CONFIGS.values()
            for ext in cfg["extensions"]
        }

        lsp_errors: list[str] = []
        files_checked: list[str] = []
        if run_lsp:
            for fp in target_files:
                if fp.suffix.lower() not in supported_exts:
                    continue
                files_checked.append(str(fp))
                if lsp_runner is not None:
                    diag_res = await lsp_runner(str(fp))
                else:
                    diag_res = await self._lsp.execute({"action": "diagnostics", "file_path": str(fp)})
                if not diag_res.ok:
                    lsp_errors.append(f"{fp.name}: {diag_res.error or diag_res.output}")
                elif "[Error]" in diag_res.output or "SyntaxError" in diag_res.output:
                    lsp_errors.append(diag_res.output)

        test_rc: Optional[int] = None
        test_out = ""
        test_ok = True
        if test_command and test_command.strip():
            run_cmd = test_command
            is_hardline, _, matched = check_dangerous_command(run_cmd)
            if is_hardline:
                return VerificationReport(
                    passed=False,
                    files_checked=files_checked,
                    lsp_diagnostics=lsp_errors,
                    test_command=test_command,
                    test_returncode=1,
                    test_output=f"Blocked by hardline command guard: {matched}",
                    diff_stat="",
                )
            if os.name == "nt" and run_cmd.lstrip().startswith(('"', "'")):
                run_cmd = f"& {run_cmd.lstrip()}"
            if cmd_runner is not None:
                cmd_res = await cmd_runner(run_cmd, str(ws))
            else:
                exec_env = scoped_env()
                exec_env["PYTHONDONTWRITEBYTECODE"] = "1"
                cmd_res = await run_local_command(run_cmd, cwd=str(ws), env=exec_env)
            test_ok = bool(cmd_res.ok)
            test_rc = (cmd_res.metadata or {}).get("returncode", 0 if test_ok else 1)
            combined = "\n".join(part for part in (cmd_res.output.strip(), (cmd_res.error or "").strip()) if part)
            test_out = combined[:4000]

        diff_stat = ""
        repo_root = (checkpoint.repo_root if checkpoint else None) or resolve_git_root(ws)
        if repo_root is not None:
            ds = _git_cmd(["diff", "--stat"], repo_root)
            if ds.returncode == 0:
                diff_stat = ds.stdout.strip()

        passed = (len(lsp_errors) == 0) and test_ok
        return VerificationReport(
            passed=passed,
            files_checked=files_checked,
            lsp_diagnostics=lsp_errors,
            test_command=test_command,
            test_returncode=test_rc,
            test_output=test_out,
            diff_stat=diff_stat,
        )

    async def execute_and_verify(
        self,
        run: PlanVerifyRun,
        agent_executor: Callable[[str], Awaitable[str]],
        test_command: Optional[str] = None,
        max_retries: int = 2,
        auto_rollback: bool = True,
        verify_each_step: bool = False,
        files: Optional[list[str]] = None,
        cmd_runner: Optional[Callable[[str, str], Awaitable[Any]]] = None,
        lsp_runner: Optional[Callable[[str], Awaitable[Any]]] = None,
        context_manager: Optional[Any] = None,
        session_id: Optional[str] = None,
    ) -> PlanVerifyRun:
        run.status = "running"
        ws_str = str(run.workspace)

        for step in run.steps:
            step.status = "in_progress"
            step.attempts += 1
            step_prompt = (
                f"Overall Goal: {run.goal}\n"
                f"Workspace directory: {ws_str}\n"
                f"Execute Step {step.index}/{len(run.steps)}: {step.description}\n"
                f"Make the edits inside {ws_str} cleanly."
            )
            step.notes = await agent_executor(step_prompt)

            if verify_each_step:
                report = await self.verify_workspace(
                    run.workspace, files=files, test_command=test_command,
                    checkpoint=run.checkpoint, cmd_runner=cmd_runner, lsp_runner=lsp_runner,
                )
                run.latest_verification = report
                step.status = "verified" if report.passed else "failed"
            else:
                step.status = "verified"

        # Final verification + retry loop
        report = await self.verify_workspace(
            run.workspace, files=files, test_command=test_command,
            checkpoint=run.checkpoint, cmd_runner=cmd_runner, lsp_runner=lsp_runner,
        )
        run.latest_verification = report

        retries = 0
        while not report.passed and retries < max_retries:
            retries += 1
            err_context = "\n".join(report.lsp_diagnostics)
            if report.test_output:
                err_context += f"\nTest command `{report.test_command}` failed (exit {report.test_returncode}):\n{report.test_output}"
            fix_prompt = (
                f"Verification FAILED for goal '{run.goal}' in workspace {ws_str}.\n"
                f"Fix all errors below (retry {retries}/{max_retries}):\n{err_context}"
            )
            await agent_executor(fix_prompt)
            report = await self.verify_workspace(
                run.workspace, files=files, test_command=test_command,
                checkpoint=run.checkpoint, cmd_runner=cmd_runner, lsp_runner=lsp_runner,
            )
            run.latest_verification = report

        if report.passed:
            run.status = "verified"
            for step in run.steps:
                if step.status != "verified":
                    step.status = "verified"
        else:
            if auto_rollback:
                self.rollback(run.checkpoint)
                run.rolled_back = True
                run.status = "rolled_back"
                for step in run.steps:
                    step.status = "rolled_back"
            else:
                run.status = "failed"
                for step in run.steps:
                    if step.status == "in_progress":
                        step.status = "failed"

        if context_manager is not None and session_id:
            try:
                state = context_manager.get_task_state(session_id)
                if report.passed:
                    state.completed_tasks = [s.description for s in run.steps]
                    state.pending_tasks = []
                    state.current_subtask = ""
                else:
                    state.add_error("; ".join(report.lsp_diagnostics) or report.test_output[:200])
                context_manager.save_task_state(state)
            except Exception as exc:
                logger.debug("plan_verify.task_state_post_failed", error=str(exc))

        return run
