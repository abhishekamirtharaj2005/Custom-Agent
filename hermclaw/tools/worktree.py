"""Git Worktree isolation manager for parallel and sandboxed coding sub-agents.

Allows `DelegateTool`, `SwarmOrchestrator`, and `PlanVerifyEngine` to execute
code edits inside isolated temporary git worktrees without clobbering the
main working tree, inspect diffs, merge clean branches back, or discard failed attempts.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Optional

import structlog

from hermclaw.config import hermclaw_home

logger = structlog.get_logger(__name__)


class WorktreeError(RuntimeError):
    """Raised when a git worktree lifecycle operation fails."""


@dataclasses.dataclass
class WorktreeSession:
    task_id: str
    repo_root: Path
    worktree_path: Path
    branch_name: str
    base_sha: str
    base_branch: Optional[str] = None


@dataclasses.dataclass
class WorktreeMergeResult:
    ok: bool
    merged: bool
    commit_sha: Optional[str] = None
    conflicts: list[str] = dataclasses.field(default_factory=list)
    message: str = ""


def _run_git(args: list[str], cwd: Path, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def resolve_git_root(path: Path | str) -> Optional[Path]:
    """Return the enclosing git repository root, or None if not inside a repo."""
    p = Path(os.path.expanduser(str(path))).resolve()
    if p.is_file():
        p = p.parent
    if not p.exists():
        return None
    res = _run_git(["rev-parse", "--show-toplevel"], p)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    return Path(res.stdout.strip()).resolve()


class WorktreeManager:
    """Manages isolated git worktree lifecycles per delegated task."""

    def __init__(self, worktrees_root: Optional[Path] = None) -> None:
        self.worktrees_root = worktrees_root or (hermclaw_home() / "worktrees")
        self.worktrees_root.mkdir(parents=True, exist_ok=True)
        self._sessions: dict[str, WorktreeSession] = {}

    def get(self, task_id: str) -> Optional[WorktreeSession]:
        return self._sessions.get(task_id)

    def list_sessions(self) -> list[WorktreeSession]:
        return list(self._sessions.values())

    def create(
        self,
        repo_path: Path | str,
        task_id: Optional[str] = None,
        base_ref: str = "HEAD",
    ) -> WorktreeSession:
        """Create a new isolated git worktree and branch for a sub-agent task."""
        repo_root = resolve_git_root(repo_path)
        if repo_root is None:
            raise WorktreeError(f"Path '{repo_path}' is not inside a git repository.")

        head_res = _run_git(["rev-parse", base_ref], repo_root)
        if head_res.returncode != 0:
            raise WorktreeError(
                f"Cannot resolve '{base_ref}' in '{repo_root}' (repository needs at least one commit): {head_res.stderr.strip()}"
            )
        base_sha = head_res.stdout.strip()

        branch_res = _run_git(["symbolic-ref", "--short", "HEAD"], repo_root)
        base_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else None

        tid = task_id or uuid.uuid4().hex[:8]
        branch_name = f"hermclaw/wt-{tid}"
        wt_path = (self.worktrees_root / f"wt_{tid}_{uuid.uuid4().hex[:4]}").resolve()

        add_res = _run_git(["worktree", "add", "-b", branch_name, str(wt_path), base_sha], repo_root)
        if add_res.returncode != 0:
            raise WorktreeError(f"git worktree add failed: {add_res.stderr.strip()}")

        session = WorktreeSession(
            task_id=tid,
            repo_root=repo_root,
            worktree_path=wt_path,
            branch_name=branch_name,
            base_sha=base_sha,
            base_branch=base_branch,
        )
        self._sessions[tid] = session
        logger.info("worktree.created", task_id=tid, branch=branch_name, path=str(wt_path))
        return session

    def status_and_diff(self, session: WorktreeSession) -> tuple[list[str], str]:
        """Return (changed_files, unified_diff) inside the worktree relative to base_sha."""
        if not session.worktree_path.exists():
            return [], ""

        skip = {"__pycache__", ".pytest_cache", ".ruff_cache"}
        st = _run_git(["status", "--porcelain", "-uall"], session.worktree_path)
        changed = [
            line[3:].strip().strip('"')
            for line in st.stdout.splitlines()
            if line.strip() and not any(part in skip for part in Path(line[3:].strip().strip('"')).parts)
        ]

        # Also check commits already made on the worktree branch since base_sha
        diff_committed = _run_git(["diff", "--name-only", session.base_sha, "HEAD"], session.worktree_path)
        for line in diff_committed.stdout.splitlines():
            p = line.strip()
            if p and p not in changed and not any(part in skip for part in Path(p).parts):
                changed.append(p)

        uncommitted_diff = _run_git(["diff", "HEAD"], session.worktree_path).stdout
        committed_diff = _run_git(["diff", session.base_sha, "HEAD"], session.worktree_path).stdout
        combined_diff = "\n".join(part for part in (committed_diff.strip(), uncommitted_diff.strip()) if part)
        return changed, combined_diff

    def commit_pending(self, session: WorktreeSession, message: Optional[str] = None) -> bool:
        """Stage and commit any dirty files inside the worktree. Returns True if a commit was made."""
        if not session.worktree_path.exists():
            return False

        # Clean python/test bytecode caches so they never get committed into git history
        for cache_dir_name in ("__pycache__", ".pytest_cache", ".ruff_cache"):
            for cp in list(session.worktree_path.rglob(cache_dir_name)):
                if cp.is_dir():
                    shutil.rmtree(cp, ignore_errors=True)

        st = _run_git(["status", "--porcelain"], session.worktree_path)
        if not st.stdout.strip():
            return False

        add_res = _run_git(["add", "-A"], session.worktree_path)
        if add_res.returncode != 0:
            raise WorktreeError(f"git add failed in worktree: {add_res.stderr.strip()}")

        msg = message or f"hermclaw: sub-agent task {session.task_id}"
        commit_res = _run_git(
            [
                "-c", "user.name=HermClaw Subagent",
                "-c", "user.email=hermclaw@local",
                "commit", "-m", msg,
            ],
            session.worktree_path,
        )
        if commit_res.returncode != 0:
            raise WorktreeError(f"git commit failed in worktree: {commit_res.stderr.strip()}")
        return True

    def merge_back(
        self,
        session: WorktreeSession,
        commit_message: Optional[str] = None,
        cleanup: bool = True,
    ) -> WorktreeMergeResult:
        """Commit pending worktree edits, merge into the base repository, and optionally clean up."""
        self.commit_pending(session, message=commit_message)

        ahead_res = _run_git(["rev-list", "--count", f"{session.base_sha}..{session.branch_name}"], session.repo_root)
        ahead_count = int(ahead_res.stdout.strip() or "0") if ahead_res.returncode == 0 else 0
        if ahead_count == 0:
            if cleanup:
                self.remove(session, delete_branch=True)
            return WorktreeMergeResult(ok=True, merged=False, message="No changes produced in worktree.")

        merge_msg = commit_message or f"Merge sub-agent worktree {session.task_id} ({session.branch_name})"
        merge_res = _run_git(
            [
                "-c", "user.name=HermClaw",
                "-c", "user.email=hermclaw@local",
                "merge", "--no-ff", "-m", merge_msg, session.branch_name,
            ],
            session.repo_root,
        )
        if merge_res.returncode != 0:
            # Parse conflict files before aborting so base repo stays clean
            st = _run_git(["diff", "--name-only", "--diff-filter=U"], session.repo_root)
            conflicts = [c.strip() for c in st.stdout.splitlines() if c.strip()]
            _run_git(["merge", "--abort"], session.repo_root)
            return WorktreeMergeResult(
                ok=False,
                merged=False,
                conflicts=conflicts,
                message=f"Merge conflict merging {session.branch_name}: {merge_res.stderr.strip() or merge_res.stdout.strip()}",
            )

        head_sha = _run_git(["rev-parse", "HEAD"], session.repo_root).stdout.strip()
        if cleanup:
            self.remove(session, delete_branch=True)

        return WorktreeMergeResult(
            ok=True,
            merged=True,
            commit_sha=head_sha,
            message=f"Merged {ahead_count} commit(s) from {session.branch_name} cleanly ({head_sha[:8]}).",
        )

    def remove(self, session: WorktreeSession, delete_branch: bool = True) -> None:
        """Tear down worktree directory and prune git worktree metadata."""
        if session.worktree_path.exists():
            rem = _run_git(["worktree", "remove", "--force", str(session.worktree_path)], session.repo_root)
            if rem.returncode != 0 or session.worktree_path.exists():
                shutil.rmtree(session.worktree_path, ignore_errors=True)
        _run_git(["worktree", "prune"], session.repo_root)
        if delete_branch:
            _run_git(["branch", "-D", session.branch_name], session.repo_root)
        self._sessions.pop(session.task_id, None)
        logger.info("worktree.removed", task_id=session.task_id, branch=session.branch_name)
