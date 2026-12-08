"""Autonomous Self-Healing and Error Auto-Recovery Engine for Hermclaw.

Intercepts failed tool executions, diagnoses root causes, attempts transparent
auto-remediation (e.g. creating missing parent directories, fixing path separators),
and enriches unrecoverable errors with actionable diagnostic hints so LLMs can
self-correct immediately on the next iteration without halting.
"""

from __future__ import annotations

import datetime
import os
import re
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.tools.base import ToolABC, ToolResult

logger = structlog.get_logger(__name__)


class SelfHealingEngine:
    """Detects, heals, and diagnoses tool execution errors."""

    def __init__(self) -> None:
        self.total_errors: int = 0
        self.auto_healed: int = 0
        self.diagnoses_injected: int = 0
        self.healing_history: list[dict[str, Any]] = []

    async def heal_or_diagnose(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: Optional[ToolABC] = None,
        dispatcher: Optional[Any] = None,
    ) -> ToolResult:
        """Main entry point: attempt auto-remediation first, otherwise inject actionable diagnosis."""
        if result.ok and not result.error:
            return result
        if args.get("_sentinel_healed"):
            return result

        self.total_errors += 1
        err_str = str(result.error or result.output or "")

        # Do not auto-heal security/policy denials
        meta = getattr(result, "metadata", None) or {}
        if meta.get("blocked_by") in ("sentinel", "web_policy", "hardline", "approval_gate"):
            return result

        # ------------------------------------------------------------------
        # 1. Transparent Auto-Remediation Strategies
        # ------------------------------------------------------------------
        if tool is not None:
            # Strategy A: Missing parent directory for file operations
            healed = await self._heal_missing_directory(tool_name, args, result, tool, err_str, dispatcher=dispatcher)
            if healed is not None:
                self.auto_healed += 1
                self._record_event(tool_name, "missing_directory", "Auto-created missing parent directories and retried successfully")
                return healed

            # Strategy B: Windows path slash normalization
            healed = await self._heal_path_separators(tool_name, args, result, tool, err_str, dispatcher=dispatcher)
            if healed is not None:
                self.auto_healed += 1
                self._record_event(tool_name, "path_separator_normalized", "Normalized file path slashes and retried successfully")
                return healed

        # ------------------------------------------------------------------
        # 2. Autonomous Diagnostic Enrichment (Actionable Guidance for Model)
        # ------------------------------------------------------------------
        diagnosis = self._generate_diagnosis(tool_name, args, err_str)
        if diagnosis:
            self.diagnoses_injected += 1
            enriched_error = (
                f"{result.error or 'Tool execution failed'}\n\n"
                f"[AUTONOMOUS SELF-HEALING DIAGNOSIS]\n"
                f"{diagnosis}"
            )
            self._record_event(tool_name, "diagnostic_injected", diagnosis[:120])
            return ToolResult(
                ok=False,
                output=result.output,
                error=enriched_error,
                metadata={**(result.metadata or {}), "self_healing_diagnosed": True},
            )

        return result

    # ----------------------------------------------------------------------
    # Auto-Remediation Implementations
    # ----------------------------------------------------------------------

    @staticmethod
    def _is_path_healing_permitted(path_str: str, tool: ToolABC, dispatcher: Optional[Any]) -> bool:
        sentinel = getattr(dispatcher, "sentinel", None) if dispatcher is not None else None
        if sentinel is not None:
            ok, _ = sentinel.check_path_safety(path_str, operation="write")
            if not ok:
                return False
        else:
            from hermclaw.sentinel.permissions import is_protected_path
            from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope

            blocked, _ = is_protected_path(path_str)
            if blocked:
                return False
            scope = getattr(tool, "_scope", None)
            if scope:
                try:
                    ensure_within_scope(path_str, scope)
                except PathOutsideScopeError:
                    return False
        return True

    async def _heal_missing_directory(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: ToolABC,
        err_str: str,
        dispatcher: Optional[Any] = None,
    ) -> Optional[ToolResult]:
        """Automatically create missing parent directories if file_write or file operation failed."""
        is_missing_dir_err = any(
            phrase in err_str.lower()
            for phrase in [
                "no such file or directory",
                "pathnotfound",
                "cannot find the path specified",
                "system cannot find the path",
                "directory not found",
            ]
        )
        if not is_missing_dir_err:
            return None

        # Look for path argument
        target_path_str = (
            args.get("path")
            or args.get("file_path")
            or args.get("target_file")
            or args.get("destination")
        )
        if not target_path_str:
            return None

        if not self._is_path_healing_permitted(str(target_path_str), tool, dispatcher):
            logger.warning("self_healing.blocked_unsafe_path", path=str(target_path_str), tool=tool_name)
            return None

        try:
            target_path = Path(os.path.expanduser(str(target_path_str)))
            parent_dir = target_path.parent
            if parent_dir and not parent_dir.exists():
                parent_dir.mkdir(parents=True, exist_ok=True)
                logger.info("self_healing.created_missing_parent_dir", dir=str(parent_dir), tool=tool_name)

                # Retry tool execution cleanly
                if dispatcher is not None and callable(getattr(dispatcher, "dispatch", None)):
                    retry_args = {**args, "_sentinel_healed": True}
                    retry_res = await dispatcher.dispatch(tool_name, retry_args)
                else:
                    retry_res = await tool.execute(args)
                if retry_res.ok:
                    healing_notice = f"[✨ Self-Healed: Created missing parent directory '{parent_dir}']\n"
                    return ToolResult(
                        ok=True,
                        output=f"{healing_notice}{retry_res.output}".strip(),
                        error=None,
                        metadata={**(retry_res.metadata or {}), "self_healed": True, "healing_action": "created_directory"},
                    )
        except Exception as exc:
            logger.debug("self_healing.dir_heal_failed", error=str(exc))

        return None

    async def _heal_path_separators(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: ToolABC,
        err_str: str,
        dispatcher: Optional[Any] = None,
    ) -> Optional[ToolResult]:
        """Normalize mixed or escaped slashes in paths on Windows."""
        if os.name != "nt":
            return None

        target_path_str = args.get("path") or args.get("file_path") or args.get("target_file")
        if not target_path_str or not isinstance(target_path_str, str):
            return None

        if "/" in target_path_str and "\\" in target_path_str:
            normalized = target_path_str.replace("/", "\\")
            if not self._is_path_healing_permitted(normalized, tool, dispatcher):
                return None
            new_args = dict(args)
            for k in ("path", "file_path", "target_file"):
                if k in new_args:
                    new_args[k] = normalized

            try:
                if dispatcher is not None and callable(getattr(dispatcher, "dispatch", None)):
                    new_args["_sentinel_healed"] = True
                    retry_res = await dispatcher.dispatch(tool_name, new_args)
                else:
                    retry_res = await tool.execute(new_args)
                if retry_res.ok:
                    return ToolResult(
                        ok=True,
                        output=f"[✨ Self-Healed: Normalized path format]\n{retry_res.output}".strip(),
                        error=None,
                        metadata={**(retry_res.metadata or {}), "self_healed": True},
                    )
            except Exception:
                pass

        return None

    # ----------------------------------------------------------------------
    # Diagnostic Rules Engine
    # ----------------------------------------------------------------------

    def _generate_diagnosis(self, tool_name: str, args: dict[str, Any], err_str: str) -> Optional[str]:
        """Examine error output and generate crisp, actionable advice for the agent."""
        lower_err = err_str.lower()

        # Rule 1: Missing Python module
        mod_match = re.search(r"ModuleNotFoundError:\s+No module named ['\"]([^'\"]+)['\"]", err_str) or \
                    re.search(r"ImportError:\s+cannot import name .* from ['\"]([^'\"]+)['\"]", err_str)
        if mod_match:
            pkg = mod_match.group(1).split(".")[0]
            return (
                f"• Root Cause: Missing Python dependency '{pkg}'.\n"
                f"• Recommended Next Action: Use the 'shell' tool to run: pip install {pkg}\n"
                f"• After installing, immediately re-run your previous command or script."
            )

        # Rule 2: Missing Node/NPM module
        node_match = re.search(r"Cannot find module ['\"]([^'\"]+)['\"]", err_str) or \
                     re.search(r"npm ERR! missing: ([^,\s]+)", err_str)
        if node_match:
            pkg = node_match.group(1)
            return (
                f"• Root Cause: Missing Node.js package '{pkg}'.\n"
                f"• Recommended Next Action: Use the 'shell' tool to run: npm install {pkg}\n"
                f"• After installation completes, re-run your command."
            )

        # Rule 3: Command Not Found / Unrecognized Executable
        if any(p in lower_err for p in ["is not recognized as an internal or external command", "command not found", "the term"]):
            cmd_name = args.get("command", "").split()[0] if args.get("command") else "command"
            return (
                f"• Root Cause: The executable '{cmd_name}' is not in the system PATH or is not installed.\n"
                f"• Recommended Next Action:\n"
                f"  1. Verify if '{cmd_name}' is available via python (e.g. 'python -m {cmd_name}' or 'pip show {cmd_name}').\n"
                f"  2. Or check current directory with list_dir to see available tools/scripts.\n"
                f"  3. If missing, install it or use an alternative standard tool (like python, git, or powershell built-ins)."
            )

        # Rule 4: Git Repository Not Initialized
        if "not a git repository" in lower_err:
            return (
                f"• Root Cause: Current working directory is not a Git repository.\n"
                f"• Recommended Next Action: Run 'git init' using the shell tool or navigate to the correct project root."
            )

        # Rule 5: File Permission / Access Denied
        if any(p in lower_err for p in ["permission denied", "access is denied", "[errno 13]"]):
            return (
                f"• Root Cause: File permission or active file lock prevents modification.\n"
                f"• Recommended Next Action:\n"
                f"  1. Ensure the file is not currently open in another running process or application.\n"
                f"  2. If writing a temporary file, write to $env:TEMP or within the active workspace folder."
            )

        # Rule 6: Python Syntax Error
        if "syntaxerror:" in lower_err:
            line_match = re.search(r"line (\d+)", err_str, re.IGNORECASE)
            line_info = f" around line {line_match.group(1)}" if line_match else ""
            return (
                f"• Root Cause: Syntax error in Python code{line_info}.\n"
                f"• Recommended Next Action: Inspect the code snippet, correct the syntax (quotes, brackets, or indentation), and re-execute."
            )

        # Rule 7: JSON Parsing Error in arguments
        if "jsondecodeerror" in lower_err or "expecting" in lower_err:
            return (
                f"• Root Cause: Malformed JSON argument.\n"
                f"• Recommended Next Action: Ensure all string values are properly escaped and valid JSON format is supplied."
            )

        # Rule 8: Scheduler Missing Parameters or Formatting Errors
        if tool_name == "scheduler" and any(
            p in lower_err
            for p in [
                "'schedule' is required",
                "'prompt' is required",
                "missing required parameter",
                "cannot parse duration",
                "missing 'schedule'",
            ]
        ):
            return (
                "• Root Cause: The scheduler tool was invoked with missing timing ('schedule') or message ('prompt') arguments for action='create'.\n"
                "• Recommended Next Action: Call 'scheduler' with full parameters:\n"
                "  {\n"
                "    \"action\": \"create\",\n"
                "    \"task_type\": \"interval\",  // or \"once\" for single reminder\n"
                "    \"schedule\": \"1m\",          // e.g. \"30s\", \"1m\", \"15m\", \"2h\"\n"
                "    \"prompt\": \"Reminder text to display\",\n"
                "    \"name\": \"Task description\"\n"
                "  }"
            )

        return None

    def _record_event(self, tool_name: str, event_type: str, detail: str) -> None:
        self.healing_history.append({
            "tool": tool_name,
            "type": event_type,
            "detail": detail,
            "timestamp": os.environ.get("MOCK_TIME") or datetime.datetime.now(datetime.timezone.utc).isoformat(),
        })
        if len(self.healing_history) > 100:
            self.healing_history.pop(0)

    def get_stats(self) -> dict[str, Any]:
        """Return operational telemetry for self-healing."""
        return {
            "total_errors": self.total_errors,
            "auto_healed": self.auto_healed,
            "diagnoses_injected": self.diagnoses_injected,
            "recovery_rate_pct": round((self.auto_healed / self.total_errors * 100), 1) if self.total_errors else 100.0,
            "recent_events": self.healing_history[-10:],
        }
