"""Git checkpoint management tool.

Provides automatic git checkpoint creation, diff viewing,
rollback, and stash management for the agent's coding workflow.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Optional

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec


class GitTool(ToolABC):
    """Git operations for checkpoint management."""

    def __init__(self, default_cwd: Optional[str] = None) -> None:
        self._default_cwd = default_cwd

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="git",
            description=(
                "Git checkpoint management. Actions: status (working tree status), "
                "diff (show changes), checkpoint (commit all changes with message), "
                "log (recent commits), rollback (undo last checkpoint), stash (save/pop changes), "
                "branch (create/switch branches), init (initialize repo)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["status", "diff", "checkpoint", "log", "show", "rollback", "stash", "branch", "init"],
                    },
                    "message": {"type": "string", "description": "Commit message (checkpoint)."},
                    "path": {"type": "string", "description": "Working directory path."},
                    "branch_name": {"type": "string", "description": "Branch name (branch action)."},
                    "stash_action": {
                        "type": "string",
                        "enum": ["save", "pop", "list", "drop"],
                        "description": "Stash sub-action.",
                    },
                    "n": {"type": "integer", "description": "Number of log entries. Default: 10."},
                },
                "required": ["action"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args.get("action", "")
        raw_path = args.get("path")
        if self._default_cwd:
            if not raw_path or raw_path == ".":
                cwd = self._default_cwd
            else:
                p = Path(raw_path)
                cwd = str((Path(self._default_cwd) / p).resolve()) if not p.is_absolute() else raw_path
        else:
            cwd = raw_path or "."

        try:
            if action == "status":
                return await self._run_git(["status", "--short", "--branch"], cwd)

            elif action == "diff":
                result = await self._run_git(["diff", "--stat"], cwd)
                if result.ok:
                    detailed = await self._run_git(["diff"], cwd)
                    output = result.output
                    if detailed.ok and detailed.output:
                        diff_text = detailed.output
                        if len(diff_text) > 5000:
                            diff_text = diff_text[:5000] + "\n... [truncated]"
                        output += "\n\n" + diff_text
                    return ToolResult(ok=True, output=output)
                return result

            elif action == "checkpoint":
                message = args.get("message", f"Checkpoint at {time.strftime('%Y-%m-%d %H:%M:%S')}")
                add_result = await self._run_git(["add", "-A"], cwd)
                if not add_result.ok:
                    return add_result
                return await self._run_git(["commit", "-m", message, "--allow-empty"], cwd)

            elif action == "log":
                n = max(1, min(int(args.get("n") or 10), 200))
                return await self._run_git(
                    ["log", "--oneline", f"-{n}", "--decorate", "--graph"],
                    cwd,
                )

            elif action == "show":
                n = max(1, min(int(args.get("n") or 1), 50))
                return await self._run_git(
                    ["log", f"-{n}", "--stat", "--format=Commit: %H%nAuthor: %an <%ae>%nDate: %ai%nMessage: %s%n"],
                    cwd,
                )

            elif action == "rollback":
                return await self._run_git(["reset", "--soft", "HEAD~1"], cwd)

            elif action == "stash":
                stash_action = args.get("stash_action", "save")
                if stash_action == "save":
                    return await self._run_git(["stash", "push", "-m", f"hermclaw-stash-{int(time.time())}"], cwd)
                elif stash_action == "pop":
                    return await self._run_git(["stash", "pop"], cwd)
                elif stash_action == "list":
                    return await self._run_git(["stash", "list"], cwd)
                elif stash_action == "drop":
                    return await self._run_git(["stash", "drop"], cwd)
                else:
                    return ToolResult(ok=False, output="", error=f"Unknown stash action: {stash_action}")

            elif action == "branch":
                branch_name = str(args.get("branch_name") or "").strip()
                if not branch_name:
                    return await self._run_git(["branch", "-a"], cwd)
                if branch_name.startswith("-"):
                    return ToolResult(ok=False, output="", error=f"Invalid branch name: {branch_name!r}")
                existing = await self._run_git(["branch", "--list", branch_name], cwd)
                if existing.ok and branch_name in existing.output:
                    return await self._run_git(["checkout", branch_name], cwd)
                return await self._run_git(["checkout", "-b", branch_name], cwd)

            elif action == "init":
                return await self._run_git(["init"], cwd)

            else:
                return ToolResult(ok=False, output="", error=f"Unknown action: {action}")

        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Git error: {exc}")

    async def _run_git(self, cmd: list[str], cwd: str) -> ToolResult:
        try:
            import structlog
            _log = structlog.get_logger(__name__)
            _log.debug("git.run_command", cmd=["git"] + cmd, cwd=cwd)

            proc = await asyncio.create_subprocess_exec(
                "git",
                *cmd,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=30)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                return ToolResult(ok=False, output="", error="Git command timed out after 30s.")

            stdout_s = stdout_b.decode("utf-8", errors="replace")
            stderr_s = stderr_b.decode("utf-8", errors="replace")
            output = stdout_s
            if stderr_s:
                if proc.returncode != 0:
                    output += "\n" + stderr_s
                else:
                    _log.debug("git.stderr_on_success", stderr=stderr_s[:200])
            if not output.strip() and proc.returncode == 0:
                output = "(command completed successfully but produced no output)"
            if len(output) > 8000:
                output = output[:8000] + "\n... [truncated]"
            return ToolResult(
                ok=proc.returncode == 0,
                output=output.strip(),
                error=stderr_s.strip() if proc.returncode != 0 else None,
            )
        except FileNotFoundError:
            return ToolResult(ok=False, output="", error="Git not found. Install git first.")
        except subprocess.TimeoutExpired:
            return ToolResult(ok=False, output="", error="Git command timed out.")
