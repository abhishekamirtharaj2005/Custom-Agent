"""Autonomous Self-Healing and Error Auto-Recovery Engine for Hermclaw.

Intercepts failed tool executions, diagnoses root causes, attempts transparent
auto-remediation (e.g. creating missing parent directories, fixing path separators),
and enriches unrecoverable errors with actionable diagnostic hints so LLMs can
self-correct immediately on the next iteration without halting.
"""

from __future__ import annotations

import datetime
import difflib
import os
import re
import shlex
import shutil
import sys
import sysconfig
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.tools.base import ToolABC, ToolResult

logger = structlog.get_logger(__name__)


def _is_windows() -> bool:
    """Indirection around os.name so cross-platform tests can simulate Windows safely."""
    return os.name == "nt"

_SAFE_PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_NPM_PKG_RE = re.compile(r"^(?:@[a-z0-9-~][a-z0-9-._~]*/)?[a-z0-9-~][a-z0-9-._~]{0,127}$")
_SAFE_CLI_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,48}$")
_WINGET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{2,96}$")

_NON_INSTALLABLE_COMMANDS = frozenset({
    "cd", "dir", "ls", "echo", "pwd", "set", "export", "unset", "alias", "source",
    "exit", "cls", "clear", "cat", "type", "head", "tail", "grep", "rm", "del",
    "cp", "copy", "mv", "move", "mkdir", "rmdir", "chmod", "chown", "sudo", "su",
    "ps", "kill", "pkill", "whoami", "which", "where", "true", "false", "test",
    "eval", "exec", "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish",
    "python", "python3", "pip", "pip3", "winget", "brew", "apt", "apt-get",
    "choco", "scoop",
})

_PYTHON_IMPORT_TO_PKG: dict[str, str] = {
    "cv2": "opencv-python",
    "pil": "Pillow",
    "sklearn": "scikit-learn",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "fitz": "PyMuPDF",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "crypto": "pycryptodome",
    "cryptodome": "pycryptodomex",
    "serial": "pyserial",
    "usb": "pyusb",
    "dateutil": "python-dateutil",
    "yt_dlp": "yt-dlp",
    "magic": "python-magic-bin" if os.name == "nt" else "python-magic",
    "wx": "wxPython",
    "gi": "PyGObject",
    "dns": "dnspython",
    "jwt": "PyJWT",
    "googleapiclient": "google-api-python-client",
}

_PYPI_CLI_TOOLS: dict[str, str] = {
    "yt-dlp": "yt-dlp",
    "yt_dlp": "yt-dlp",
    "pytest": "pytest",
    "ruff": "ruff",
    "mypy": "mypy",
    "black": "black",
    "isort": "isort",
    "flake8": "flake8",
    "uvicorn": "uvicorn",
    "gunicorn": "gunicorn",
    "fastapi": "fastapi",
    "streamlit": "streamlit",
    "jupyter": "jupyter",
    "ipython": "ipython",
    "http": "httpie",
    "httpie": "httpie",
    "playwright": "playwright",
    "poetry": "poetry",
    "pipx": "pipx",
    "rich": "rich-cli",
    "csvlook": "csvkit",
    "csvcut": "csvkit",
    "csvstat": "csvkit",
    "markitdown": "markitdown",
    "spotdl": "spotdl",
    "mkdocs": "mkdocs",
    "huggingface-cli": "huggingface_hub",
    "hf": "huggingface_hub",
}

_NPM_CLI_TOOLS: dict[str, str] = {
    "tsc": "typescript",
    "tsserver": "typescript",
    "eslint": "eslint",
    "prettier": "prettier",
    "vite": "vite",
    "tsx": "tsx",
    "nodemon": "nodemon",
    "serve": "serve",
    "http-server": "http-server",
}

_WINGET_APP_IDS: dict[str, str] = {
    "ffmpeg": "Gyan.FFmpeg",
    "ffprobe": "Gyan.FFmpeg",
    "git": "Git.Git",
    "gh": "GitHub.cli",
    "node": "OpenJS.NodeJS.LTS",
    "npm": "OpenJS.NodeJS.LTS",
    "npx": "OpenJS.NodeJS.LTS",
    "uv": "astral-sh.uv",
    "jq": "jqlang.jq",
    "rg": "BurntSushi.ripgrep.MSVC",
    "fd": "sharkdp.fd",
    "fzf": "junegunn.fzf",
    "curl": "cURL.cURL",
    "wget": "JernejSimoncic.Wget",
    "7z": "7zip.7zip",
    "7zz": "7zip.7zip",
    "pandoc": "JohnMacFarlane.Pandoc",
    "magick": "ImageMagick.ImageMagick",
    "sqlite3": "SQLite.SQLite",
    "docker": "Docker.DockerDesktop",
    "vlc": "VideoLAN.VLC",
    "cmake": "Kitware.CMake",
    "go": "GoLang.Go",
    "deno": "DenoLand.Deno",
    "bun": "Oven-sh.Bun",
    "aria2c": "aria2.aria2",
    "rclone": "Rclone.Rclone",
    "tesseract": "tesseract-ocr.tesseract",
    "gs": "ArtifexSoftware.Ghostscript",
    "pdftoppm": "oschwartz10612.Poppler",
    "pdftotext": "oschwartz10612.Poppler",
}

_BREW_FORMULAS: dict[str, str] = {
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "git": "git",
    "gh": "gh",
    "node": "node",
    "npm": "node",
    "uv": "uv",
    "jq": "jq",
    "rg": "ripgrep",
    "fd": "fd",
    "fzf": "fzf",
    "wget": "wget",
    "7z": "p7zip",
    "pandoc": "pandoc",
    "magick": "imagemagick",
    "sqlite3": "sqlite",
    "cmake": "cmake",
    "go": "go",
}

_APT_PACKAGES: dict[str, str] = {
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "git": "git",
    "gh": "gh",
    "node": "nodejs",
    "npm": "npm",
    "jq": "jq",
    "rg": "ripgrep",
    "fzf": "fzf",
    "curl": "curl",
    "wget": "wget",
    "7z": "p7zip-full",
    "pandoc": "pandoc",
    "magick": "imagemagick",
    "sqlite3": "sqlite3",
    "cmake": "cmake",
}

_NODE_BUILTIN_MODULES = frozenset({
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console", "constants",
    "crypto", "dgram", "diagnostics_channel", "dns", "domain", "events", "fs", "http",
    "http2", "https", "inspector", "module", "net", "os", "path", "perf_hooks", "process",
    "punycode", "querystring", "readline", "repl", "stream", "string_decoder", "timers",
    "tls", "trace_events", "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
})


class SelfHealingEngine:
    """Detects, heals, and diagnoses tool execution errors."""

    def __init__(self) -> None:
        self.total_errors: int = 0
        self.auto_healed: int = 0
        self.diagnoses_injected: int = 0
        self.healing_history: list[dict[str, Any]] = []
        self._failed_pkg_lookups: set[str] = set()
        self._last_lookup_candidates: dict[str, list[tuple[str, str]]] = {}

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

            # Strategy C: Windows PowerShell 5.1 syntax & runtime quirks
            healed = await self._heal_windows_powershell_syntax(tool_name, args, result, tool, err_str, dispatcher=dispatcher)
            if healed is not None:
                self.auto_healed += 1
                self._record_event(tool_name, "powershell_syntax_healed", "Adapted shell command for Windows PowerShell and retried successfully")
                return healed

            # Strategy D: Case-insensitive / workspace-relative path resolution
            healed = await self._heal_file_not_found(tool_name, args, result, tool, err_str, dispatcher=dispatcher)
            if healed is not None:
                self.auto_healed += 1
                self._record_event(tool_name, "path_resolved", "Resolved matching workspace path and retried successfully")
                return healed

            # Strategy E: Whitespace / line-ending normalization for file_edit
            healed = await self._heal_file_edit_whitespace(tool_name, args, result, tool, err_str, dispatcher=dispatcher)
            if healed is not None:
                self.auto_healed += 1
                self._record_event(tool_name, "file_edit_whitespace", "Matched unique line-ending/trailing-whitespace block and edited cleanly")
                return healed

            # Strategy F: Auto-install missing Python/Node packages & verified CLI software
            healed = await self._heal_missing_software(tool_name, args, result, tool, err_str, dispatcher=dispatcher)
            if healed is not None:
                self.auto_healed += 1
                self._record_event(tool_name, "software_auto_installed", "Installed missing dependency/software and re-ran command successfully")
                return healed

        # ------------------------------------------------------------------
        # 2. Autonomous Diagnostic Enrichment (Actionable Guidance for Model)
        # ------------------------------------------------------------------
        diagnosis = self._generate_diagnosis(tool_name, args, err_str, tool=tool, dispatcher=dispatcher)
        if diagnosis:
            self.diagnoses_injected += 1
            base_err = result.error or result.output or "Tool execution failed"
            enriched_error = (
                f"{base_err}\n\n"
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
    def _is_path_healing_permitted(
        path_str: str,
        tool: Optional[ToolABC],
        dispatcher: Optional[Any],
        *,
        operation: str = "write",
    ) -> bool:
        sentinel = getattr(dispatcher, "sentinel", None) if dispatcher is not None else None
        if sentinel is not None:
            ok, _ = sentinel.check_path_safety(path_str, operation=operation)
            if not ok:
                return False
        else:
            from hermclaw.sentinel.permissions import is_protected_path
            from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope

            blocked, _ = is_protected_path(path_str)
            if blocked:
                return False
            scope = getattr(tool, "_scope", None) if tool is not None else None
            if scope:
                try:
                    ensure_within_scope(path_str, scope)
                except PathOutsideScopeError:
                    return False
        return True

    @staticmethod
    async def _retry_tool_call(
        tool_name: str,
        new_args: dict[str, Any],
        tool: ToolABC,
        dispatcher: Optional[Any],
        *,
        mark_healed: bool = True,
    ) -> ToolResult:
        """Re-run a healed call through ToolDispatcher (preserving SENTINEL) when available."""
        if dispatcher is not None and callable(getattr(dispatcher, "dispatch", None)):
            retry_args = dict(new_args)
            if mark_healed:
                retry_args["_sentinel_healed"] = True
            else:
                retry_args.pop("_sentinel_healed", None)
            return await dispatcher.dispatch(tool_name, retry_args)
        clean_args = {k: v for k, v in new_args.items() if k not in ("_sentinel_healed", "_healed_pkgs")}
        return await tool.execute(clean_args)

    @staticmethod
    def _split_unquoted_and(command: str) -> list[str]:
        """Split a command on unquoted `&&` tokens while preserving quoted strings."""
        parts: list[str] = []
        buf: list[str] = []
        in_sq = False
        in_dq = False
        i = 0
        n = len(command)
        while i < n:
            ch = command[i]
            if ch == "`" and in_dq and i + 1 < n:
                buf.append(ch)
                buf.append(command[i + 1])
                i += 2
                continue
            if ch == "'" and not in_dq:
                in_sq = not in_sq
                buf.append(ch)
                i += 1
                continue
            if ch == '"' and not in_sq:
                in_dq = not in_dq
                buf.append(ch)
                i += 1
                continue
            if not in_sq and not in_dq and ch == "&" and i + 1 < n and command[i + 1] == "&":
                parts.append("".join(buf).strip())
                buf = []
                i += 2
                continue
            buf.append(ch)
            i += 1
        parts.append("".join(buf).strip())
        return parts

    @classmethod
    def _translate_ps5_chaining(cls, command: str) -> Optional[str]:
        parts = cls._split_unquoted_and(command)
        if len(parts) <= 1 or any(not p for p in parts):
            return None
        expr = parts[-1]
        for seg in reversed(parts[:-1]):
            expr = f"{seg}; if ($?) {{ {expr} }}"
        return expr

    @staticmethod
    def _resolve_workspace_root(tool: ToolABC, dispatcher: Optional[Any]) -> Optional[Path]:
        for candidate in (
            getattr(tool, "_working_dir", None),
            getattr(tool, "_scope", None),
            getattr(tool, "filesystem_scope", None),
        ):
            if candidate:
                return Path(os.path.expanduser(str(candidate))).resolve()
        sentinel = getattr(dispatcher, "sentinel", None) if dispatcher is not None else None
        perms = getattr(sentinel, "permissions", None) if sentinel is not None else None
        scope = getattr(perms, "filesystem_scope", None) if perms is not None else None
        if scope:
            return Path(os.path.expanduser(str(scope))).resolve()
        return None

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
                retry_res = await self._retry_tool_call(tool_name, args, tool, dispatcher)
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
        if not _is_windows():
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
                retry_res = await self._retry_tool_call(tool_name, new_args, tool, dispatcher)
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

    async def _heal_windows_powershell_syntax(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: ToolABC,
        err_str: str,
        dispatcher: Optional[Any] = None,
    ) -> Optional[ToolResult]:
        """Auto-translate common bash/POSIX idioms that fail on Windows PowerShell 5.1."""
        if not _is_windows() or tool_name != "shell":
            return None
        cmd = str(args.get("command") or "")
        if not cmd.strip():
            return None

        lower_err = err_str.lower()
        new_cmd: Optional[str] = None
        note = ""

        # 1. `&&` statement separator rejected in PowerShell 5.1
        if "&&" in cmd and (
            "not a valid statement separator" in lower_err
            or "token '&&'" in lower_err
            or "unexpected token" in lower_err
        ):
            translated = self._translate_ps5_chaining(cmd)
            if translated and translated != cmd:
                new_cmd = translated
                note = "Translated `&&` command chain for PowerShell 5.1"

        # 1b. Quoted executable path without `&` call operator (`"C:\...\python.exe" script.py`)
        if new_cmd is None and "unexpected token" in lower_err and re.match(r"^\s*[\"'][^\"']+[\"']\s+\S+", cmd):
            new_cmd = f"& {cmd.lstrip()}"
            note = "Added PowerShell call operator `&` before quoted executable path"

        # 2. POSIX inline env assignment (`FOO=bar python ...`)
        if new_cmd is None and (
            "is not recognized as the name of a cmdlet" in lower_err
            or "term" in lower_err
        ):
            env_m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=([^\s'\";]+)\s+(.+)$", cmd, re.DOTALL)
            if env_m:
                var_name, var_val, rest_cmd = env_m.groups()
                safe_val = var_val.replace("'", "''")
                new_cmd = f"$env:{var_name}='{safe_val}'; {rest_cmd}"
                note = f"Converted POSIX env assignment `{var_name}=...` to PowerShell `$env:{var_name}`"

        # 3. `python3` alias missing on Windows when `python` / `sys.executable` works
        if new_cmd is None and re.search(r"\bpython3\b", cmd) and (
            "python3" in lower_err
            and ("not recognized" in lower_err or "cannot find" in lower_err or "term" in lower_err)
        ):
            py_target = "python" if shutil.which("python") else f"& '{sys.executable}'"
            replaced = re.sub(r"\bpython3\b", py_target, cmd)
            if replaced != cmd:
                new_cmd = replaced
                note = f"Replaced missing `python3` with `{py_target}`"

        # 4. Windows cp1252 UnicodeEncodeError on stdout
        if new_cmd is None and "unicodeencodeerror" in lower_err and "charmap" in lower_err and "PYTHONIOENCODING" not in cmd:
            new_cmd = f"$env:PYTHONIOENCODING='utf-8'; {cmd}"
            note = "Enabled UTF-8 console encoding (`PYTHONIOENCODING=utf-8`)"

        if not new_cmd or new_cmd == cmd:
            return None

        try:
            retry_res = await self._retry_tool_call(tool_name, {**args, "command": new_cmd}, tool, dispatcher)
            if retry_res.ok:
                return ToolResult(
                    ok=True,
                    output=f"[✨ Self-Healed: {note}]\n{retry_res.output}".strip(),
                    error=None,
                    metadata={**(retry_res.metadata or {}), "self_healed": True, "healing_action": "powershell_adapt"},
                )
        except Exception as exc:
            logger.debug("self_healing.ps_heal_failed", error=str(exc))
        return None

    async def _heal_file_not_found(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: ToolABC,
        err_str: str,
        dispatcher: Optional[Any] = None,
    ) -> Optional[ToolResult]:
        """Resolve case-insensitive or uniquely named workspace files when a path misses slightly."""
        if tool_name not in ("file_read", "list_dir", "file_edit", "grep_search"):
            return None
        lower_err = err_str.lower()
        if not any(p in lower_err for p in ("file not found", "directory not found", "no such file")):
            return None

        path_key = "path" if "path" in args else ("file_path" if "file_path" in args else None)
        if path_key is None or not isinstance(args.get(path_key), str):
            return None
        raw_path = str(args[path_key]).strip()
        if not raw_path:
            return None

        root = self._resolve_workspace_root(tool, dispatcher)
        expanded = Path(os.path.expanduser(raw_path))
        candidate_abs = (root / expanded).resolve() if (root is not None and not expanded.is_absolute()) else expanded.resolve()

        resolved_match: Optional[Path] = None
        want_dir = tool_name == "list_dir"

        # 1. Exact case-insensitive match in the same parent directory
        parent = candidate_abs.parent
        target_lower = candidate_abs.name.lower()
        if parent.exists() and parent.is_dir():
            matches = [
                child for child in parent.iterdir()
                if child.name.lower() == target_lower and (child.is_dir() if want_dir else child.is_file())
            ]
            if len(matches) == 1:
                resolved_match = matches[0]

        # 2. Unique case-insensitive filename match within bounded workspace tree
        if resolved_match is None and root is not None and root.exists() and not want_dir:
            skip_dirs = {".git", "node_modules", "__pycache__", ".venv", ".mypy_cache", ".pytest_cache"}
            found: list[Path] = []
            for cur_root, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d not in skip_dirs]
                rel_depth = len(Path(cur_root).relative_to(root).parts)
                if rel_depth >= 4:
                    dirs[:] = []
                for fname in files:
                    if fname.lower() == target_lower:
                        found.append(Path(cur_root) / fname)
                        if len(found) > 1:
                            break
                if len(found) > 1:
                    break
            if len(found) == 1:
                resolved_match = found[0]

        if resolved_match is None:
            return None

        op = "write" if tool_name == "file_edit" else "read"
        if not self._is_path_healing_permitted(str(resolved_match), tool, dispatcher, operation=op):
            return None

        try:
            retry_res = await self._retry_tool_call(tool_name, {**args, path_key: str(resolved_match)}, tool, dispatcher)
            if retry_res.ok:
                return ToolResult(
                    ok=True,
                    output=f"[✨ Self-Healed: Resolved path '{raw_path}' -> '{resolved_match}']\n{retry_res.output}".strip(),
                    error=None,
                    metadata={**(retry_res.metadata or {}), "self_healed": True, "healing_action": "path_resolved"},
                )
        except Exception as exc:
            logger.debug("self_healing.file_resolve_failed", error=str(exc))
        return None

    async def _heal_file_edit_whitespace(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: ToolABC,
        err_str: str,
        dispatcher: Optional[Any] = None,
    ) -> Optional[ToolResult]:
        """Match CRLF/trailing-whitespace variants uniquely when `file_edit` misses exact text."""
        if tool_name != "file_edit" or "old_text not found" not in err_str.lower():
            return None
        path_val = args.get("path")
        old_text = args.get("old_text")
        if not isinstance(path_val, str) or not isinstance(old_text, str) or not old_text.strip():
            return None

        root = self._resolve_workspace_root(tool, dispatcher)
        p = Path(os.path.expanduser(path_val))
        target_p = (root / p).resolve() if (root is not None and not p.is_absolute()) else p.resolve()
        if not target_p.exists() or not target_p.is_file():
            return None
        if not self._is_path_healing_permitted(str(target_p), tool, dispatcher, operation="write"):
            return None

        try:
            content = target_p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None

        # Normalize CRLF first, then line-by-line trailing whitespace comparison
        if old_text.replace("\r\n", "\n") in content.replace("\r\n", "\n"):
            crlf_old = old_text.replace("\r\n", "\n").replace("\n", "\r\n")
            if content.count(crlf_old) == 1:
                retry_res = await self._retry_tool_call(tool_name, {**args, "old_text": crlf_old}, tool, dispatcher)
                if retry_res.ok:
                    return ToolResult(
                        ok=True,
                        output=f"[✨ Self-Healed: Matched CRLF line endings in {target_p.name}]\n{retry_res.output}".strip(),
                        error=None,
                        metadata={**(retry_res.metadata or {}), "self_healed": True},
                    )

        file_lines = content.splitlines(keepends=True)
        needle_lines = [ln.rstrip() for ln in old_text.splitlines()]
        if not needle_lines or len(file_lines) < len(needle_lines):
            return None

        exact_hits: list[str] = []
        span = len(needle_lines)
        for idx in range(0, len(file_lines) - span + 1):
            window_stripped = [file_lines[idx + j].rstrip("\r\n").rstrip() for j in range(span)]
            if window_stripped == needle_lines:
                raw_block = "".join(file_lines[idx : idx + span]).rstrip("\r\n")
                exact_hits.append(raw_block)

        if len(exact_hits) != 1:
            return None

        retry_res = await self._retry_tool_call(tool_name, {**args, "old_text": exact_hits[0]}, tool, dispatcher)
        if retry_res.ok:
            return ToolResult(
                ok=True,
                output=f"[✨ Self-Healed: Matched trailing-whitespace variant in {target_p.name}]\n{retry_res.output}".strip(),
                error=None,
                metadata={**(retry_res.metadata or {}), "self_healed": True},
            )
        return None

    @staticmethod
    def _refresh_windows_process_path() -> None:
        """Merge latest Machine & User Registry PATH into os.environ['PATH'] after installs."""
        if not _is_windows():
            return
        try:
            import winreg

            reg_segments: list[str] = []
            for root, subkey in (
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                (winreg.HKEY_CURRENT_USER, r"Environment"),
            ):
                try:
                    with winreg.OpenKey(root, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, "Path")
                        if isinstance(val, str) and val.strip():
                            reg_segments.extend(os.path.expandvars(p.strip()) for p in val.split(";") if p.strip())
                except OSError:
                    continue
            existing = [p for p in os.environ.get("PATH", "").split(";") if p.strip()]
            seen_lower = {p.lower() for p in existing}
            merged = list(existing)
            for seg in reg_segments:
                if seg.lower() not in seen_lower:
                    seen_lower.add(seg.lower())
                    merged.append(seg)
            # Also include user/system CLI bin directories created by winget, npm, scoop, and Python Scripts
            extra_bins: list[Path] = []
            py_exe_dir = Path(sys.executable).resolve().parent
            extra_bins.extend([py_exe_dir, py_exe_dir / "Scripts"])
            scripts_path = sysconfig.get_path("scripts")
            if scripts_path:
                extra_bins.append(Path(scripts_path))
            local_app = os.environ.get("LOCALAPPDATA", "")
            if local_app:
                extra_bins.append(Path(local_app) / "Microsoft" / "WinGet" / "Links")
            app_data = os.environ.get("APPDATA", "")
            if app_data:
                extra_bins.append(Path(app_data) / "npm")
            user_prof = os.environ.get("USERPROFILE", "")
            if user_prof:
                extra_bins.append(Path(user_prof) / "scoop" / "shims")
            for bin_dir in extra_bins:
                try:
                    if bin_dir.is_dir():
                        s = str(bin_dir)
                        if s.lower() not in seen_lower:
                            seen_lower.add(s.lower())
                            merged.append(s)
                except OSError:
                    continue
            os.environ["PATH"] = ";".join(merged)
        except Exception as exc:
            logger.debug("self_healing.refresh_path_failed", error=str(exc))

    @staticmethod
    def _format_python_command(command: str) -> str:
        """Identify the Python executable used by *command* (or fallback to sys.executable)."""
        quoted_py = re.search(r'["\']([^"\']*python(?:3(?:\.\d+)?)?(?:\.exe)?)["\']', command, re.IGNORECASE)
        bare_py = re.search(r'(?:^|\s)([^\s"\']*python(?:3(?:\.\d+)?)?(?:\.exe)?)(?:\s|$)', command, re.IGNORECASE)
        py_exe = (quoted_py.group(1) if quoted_py else (bare_py.group(1) if bare_py else "")) or sys.executable
        if _is_windows():
            if py_exe.lower() in ("python", "python.exe"):
                return "python"
            return f'& "{py_exe}"' if (" " in py_exe or "\\" in py_exe or "/" in py_exe) else py_exe
        return shlex.quote(py_exe)

    @staticmethod
    def _extract_missing_cli_name(command: str, err_str: str) -> Optional[str]:
        """Extract the missing executable/CLI tool name from shell error output."""
        patterns = (
            re.compile(r"'([^']+)'\s+is not recognized as an internal or external command", re.IGNORECASE),
            re.compile(r"The term\s+'([^']+)'\s+is not recognized", re.IGNORECASE),
            re.compile(r"(?:^|:\s+)([A-Za-z0-9._-]+):\s*(?:command )?not found\b", re.IGNORECASE | re.MULTILINE),
        )
        for pat in patterns:
            m = pat.search(err_str)
            if m:
                raw = m.group(1).strip().strip("'\"").rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
                if raw.lower().endswith(".exe"):
                    raw = raw[:-4]
                if _SAFE_CLI_RE.match(raw):
                    return raw
        return None

    async def _run_shell_install(
        self,
        install_cmd: str,
        *,
        tool_name: str,
        tool: ToolABC,
        dispatcher: Optional[Any],
        timeout_s: int = 180,
    ) -> Optional[ToolResult]:
        """Execute an install or package-lookup command through SENTINEL-gated dispatcher when available."""
        if dispatcher is not None and callable(getattr(dispatcher, "dispatch", None)):
            if "shell" in getattr(dispatcher, "_tools", {}):
                return await dispatcher.dispatch(
                    "shell",
                    {"command": install_cmd, "_sentinel_healed": True, "timeout_s": timeout_s},
                )
        if tool_name == "shell":
            return await tool.execute({"command": install_cmd, "timeout_s": timeout_s})
        return None

    @staticmethod
    def _is_valid_winget_id(candidate: str) -> bool:
        """Return True when *candidate* looks like a valid WinGet package ID (not a pure version number)."""
        return bool(
            candidate
            and "." in candidate
            and any(ch.isalpha() for ch in candidate)
            and _WINGET_ID_RE.match(candidate)
        )

    @classmethod
    def _parse_winget_search_table(
        cls,
        output: str,
        target_cli: str,
    ) -> tuple[Optional[tuple[str, str]], list[tuple[str, str]]]:
        """Parse `winget search` tabular output and return (confident_winner, all_candidates).

        Cleanly handles carriage-return spinners and wide CJK characters in package names.
        """
        lines = [ln.rsplit("\r", 1)[-1].strip() for ln in (output or "").splitlines()]
        sep_idx = -1
        for i in range(1, len(lines)):
            hdr = lines[i - 1]
            if lines[i].startswith("---") and "Name" in hdr and "Id" in hdr:
                sep_idx = i
                break
        if sep_idx < 0:
            return None, []

        rows: list[tuple[str, str, str]] = []
        seen_ids: set[str] = set()
        for row in lines[sep_idx + 1 :]:
            if not row or row.startswith("--"):
                continue
            chunks = re.split(r"\s{2,}", row)
            if len(chunks) < 2:
                continue
            name = chunks[0].strip()
            app_id = chunks[1].strip()
            rest = " ".join(chunks[2:]).strip()
            if not cls._is_valid_winget_id(app_id):
                # Wide Unicode names can collapse spacing before the Id column into 1 space
                name_parts = chunks[0].rsplit(None, 1)
                if len(name_parts) == 2 and cls._is_valid_winget_id(name_parts[1]):
                    name = name_parts[0].strip()
                    app_id = name_parts[1].strip()
                    rest = " ".join(chunks[1:]).strip()
                else:
                    continue
            id_low = app_id.lower()
            if id_low in seen_ids:
                continue
            seen_ids.add(id_low)
            rows.append((name, app_id, rest))

        if not rows:
            return None, []

        target_low = target_cli.lower()
        norm_target = re.sub(r"[^a-z0-9]", "", target_low)
        scored: list[tuple[int, str, str]] = []
        for name, app_id, rest in rows:
            id_parts = app_id.split(".")
            pub_low = id_parts[0].lower()
            leaf_low = id_parts[-1].lower()
            name_low = name.lower()
            norm_name = re.sub(r"[^a-z0-9]", "", name_low)
            norm_leaf = re.sub(r"[^a-z0-9]", "", leaf_low)

            score = 0
            if name_low == target_low:
                score += 55
            elif norm_name == norm_target:
                score += 45

            if leaf_low == target_low:
                score += 55
            elif norm_leaf == norm_target:
                score += 45
            elif len(id_parts) >= 2 and id_parts[-2].lower() == target_low and leaf_low in ("cli", f"{target_low}-cli"):
                score += 45

            if re.search(rf"\bCommand:\s*{re.escape(target_low)}\b", rest, re.IGNORECASE):
                score += 80
            elif re.search(rf"\bMoniker:\s*{re.escape(target_low)}\b", rest, re.IGNORECASE):
                score += 75
            elif re.search(rf"\bTag:\s*{re.escape(target_low)}\b", rest, re.IGNORECASE):
                score += 40

            if pub_low == target_low and score > 0:
                score += 5

            scored.append((score, name, app_id))

        scored.sort(key=lambda item: item[0], reverse=True)
        candidates = [(name, app_id) for _, name, app_id in scored[:5]]
        top_score, top_name, top_id = scored[0]
        if top_score < 75:
            return None, candidates
        if len(scored) > 1 and scored[1][0] == top_score and top_score < 105:
            return None, candidates
        return (top_name, top_id), candidates

    async def _resolve_dynamic_cli_install(
        self,
        cli_name: str,
        *,
        prior_pkgs: tuple[str, ...],
        tool_name: str,
        tool: ToolABC,
        dispatcher: Optional[Any],
    ) -> tuple[Optional[tuple[str, str, str, bool]], bool]:
        """Dynamically search OS package registries for an unknown missing CLI tool.

        Returns ((install_cmd, pkg_key, label, refresh_path), blocked_by_policy).
        """
        cli_low = cli_name.lower()
        cache_key = f"{'nt' if _is_windows() else os.name}:{cli_low}"
        if cache_key in self._failed_pkg_lookups or cli_low in _NON_INSTALLABLE_COMMANDS:
            return None, False

        def _is_blocked(res: Optional[ToolResult]) -> bool:
            if res is None:
                return False
            meta = getattr(res, "metadata", None) or {}
            return meta.get("blocked_by") in ("sentinel", "web_policy", "hardline", "approval_gate")

        if _is_windows():
            if shutil.which("winget"):
                all_candidates: list[tuple[str, str]] = []
                winner: Optional[tuple[str, str]] = None
                for search_cmd in (
                    f'winget search "{cli_name}" --source winget --count 10 --accept-source-agreements --disable-interactivity',
                    f'winget search --cmd "{cli_name}" --source winget --count 8 --accept-source-agreements --disable-interactivity',
                ):
                    search_res = await self._run_shell_install(
                        search_cmd, tool_name=tool_name, tool=tool, dispatcher=dispatcher, timeout_s=25
                    )
                    if _is_blocked(search_res):
                        return None, True
                    if search_res is None or not search_res.ok:
                        continue
                    found_winner, cands = self._parse_winget_search_table(search_res.output or "", cli_name)
                    for cand in cands:
                        if cand not in all_candidates:
                            all_candidates.append(cand)
                    if found_winner is not None:
                        winner = found_winner
                        break

                if all_candidates:
                    self._last_lookup_candidates[cli_low] = all_candidates[:5]
                if winner is not None:
                    app_name, app_id = winner
                    pkg_key = f"winget:{app_id.lower()}"
                    if pkg_key not in prior_pkgs:
                        cmd = (
                            f"winget install --id {app_id} -e --source winget "
                            "--accept-package-agreements --accept-source-agreements --disable-interactivity"
                        )
                        return (cmd, pkg_key, f"software '{app_name}' ({app_id})", True), False

            if shutil.which("scoop"):
                scoop_res = await self._run_shell_install(
                    f"scoop search {cli_name}", tool_name=tool_name, tool=tool, dispatcher=dispatcher, timeout_s=25
                )
                if _is_blocked(scoop_res):
                    return None, True
                if scoop_res is not None and scoop_res.ok:
                    for raw_ln in (scoop_res.output or "").splitlines():
                        toks = raw_ln.strip().split()
                        if toks and toks[0].lower() == cli_low:
                            pkg_key = f"scoop:{cli_low}"
                            if pkg_key not in prior_pkgs:
                                return (f"scoop install {cli_low}", pkg_key, f"software '{cli_low}' via Scoop", True), False

        elif sys.platform == "darwin" and shutil.which("brew"):
            brew_res = await self._run_shell_install(
                f"brew info --formula {cli_low}", tool_name=tool_name, tool=tool, dispatcher=dispatcher, timeout_s=20
            )
            if _is_blocked(brew_res):
                return None, True
            if brew_res is not None and brew_res.ok:
                pkg_key = f"brew:{cli_low}"
                if pkg_key not in prior_pkgs:
                    return (f"brew install {cli_low}", pkg_key, f"software '{cli_low}' via Homebrew", False), False

        elif not _is_windows() and getattr(os, "geteuid", lambda: 1)() == 0:
            if shutil.which("apt-cache") and shutil.which("apt-get"):
                apt_res = await self._run_shell_install(
                    f"apt-cache show {cli_low}", tool_name=tool_name, tool=tool, dispatcher=dispatcher, timeout_s=15
                )
                if _is_blocked(apt_res):
                    return None, True
                if apt_res is not None and apt_res.ok:
                    pkg_key = f"apt:{cli_low}"
                    if pkg_key not in prior_pkgs:
                        cmd = f"DEBIAN_FRONTEND=noninteractive apt-get install -y {cli_low}"
                        return (cmd, pkg_key, f"software '{cli_low}' via apt", False), False

        self._failed_pkg_lookups.add(cache_key)
        return None, False

    async def _heal_missing_software(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolResult,
        tool: ToolABC,
        err_str: str,
        dispatcher: Optional[Any] = None,
    ) -> Optional[ToolResult]:
        """Auto-install missing Python, Node.js, Playwright, or known OS CLI dependencies and re-run."""
        if tool_name not in ("shell", "code_exec"):
            return None

        prior_pkgs = tuple(str(x) for x in (args.get("_healed_pkgs") or ()))
        if len(prior_pkgs) >= 4:
            return None

        orig_cmd = str(args.get("command") or args.get("code") or "")
        install_cmd: Optional[str] = None
        fallback_install_cmd: Optional[str] = None
        pkg_key: Optional[str] = None
        label = ""
        refresh_path = False

        # 1. Missing Playwright browser binaries
        if "executable doesn't exist at" in err_str.lower() and "playwright" in err_str.lower():
            pkg_key = "playwright:chromium"
            if pkg_key not in prior_pkgs:
                py_invoker = self._format_python_command(orig_cmd if tool_name == "shell" else "")
                install_cmd = f"{py_invoker} -m playwright install chromium"
                label = "Playwright Chromium browser"

        # 2. Missing Python module -> pip / uv pip install
        if install_cmd is None:
            mod_match = re.search(r"ModuleNotFoundError:\s+No module named ['\"]([^'\"]+)['\"]", err_str)
            if mod_match:
                top_mod = mod_match.group(1).split(".")[0].strip()
                stdlib_mods = getattr(sys, "stdlib_module_names", frozenset())
                if (
                    top_mod
                    and top_mod not in stdlib_mods
                    and _SAFE_PKG_RE.match(top_mod)
                ):
                    pkg_name = _PYTHON_IMPORT_TO_PKG.get(top_mod.lower(), top_mod)
                    pkg_key = f"py:{pkg_name.lower()}"
                    if pkg_key not in prior_pkgs and _SAFE_PKG_RE.match(pkg_name):
                        py_invoker = self._format_python_command(orig_cmd if tool_name == "shell" else "")
                        install_cmd = f"{py_invoker} -m pip install {pkg_name}"
                        if shutil.which("uv"):
                            py_raw = sys.executable
                            uv_py = f'"{py_raw}"' if _is_windows() else shlex.quote(py_raw)
                            fallback_install_cmd = f"uv pip install --python {uv_py} {pkg_name}"
                        label = f"Python package '{pkg_name}'"

        # 3. Missing Node.js module -> npm install
        if install_cmd is None and tool_name == "shell":
            node_match = re.search(r"Cannot find module ['\"]([^'\"]+)['\"]", err_str) or re.search(
                r"ERR_MODULE_NOT_FOUND[^\n]*['\"]([^'\"]+)['\"]", err_str
            )
            if node_match:
                raw_mod = node_match.group(1).strip()
                is_rel = raw_mod.startswith((".", "/", "\\", "node:")) or (len(raw_mod) > 1 and raw_mod[1] == ":")
                pkg_name = raw_mod if raw_mod.startswith("@") else raw_mod.split("/")[0]
                if (
                    not is_rel
                    and pkg_name not in _NODE_BUILTIN_MODULES
                    and _SAFE_NPM_PKG_RE.match(pkg_name)
                    and shutil.which("npm")
                ):
                    pkg_key = f"npm:{pkg_name}"
                    if pkg_key not in prior_pkgs:
                        install_cmd = f"npm install {pkg_name}"
                        label = f"Node package '{pkg_name}'"

        # 4. Missing CLI software (`ffmpeg`, `yt-dlp`, `tsc`, dynamic winget/scoop/brew/apt lookup)
        if install_cmd is None and tool_name == "shell":
            cli_name = self._extract_missing_cli_name(orig_cmd, err_str)
            if cli_name and cli_name.lower() not in _NON_INSTALLABLE_COMMANDS:
                cli_low = cli_name.lower()
                if cli_low in _PYPI_CLI_TOOLS:
                    pkg_name = _PYPI_CLI_TOOLS[cli_low]
                    pkg_key = f"py:{pkg_name.lower()}"
                    if pkg_key not in prior_pkgs:
                        py_invoker = self._format_python_command("")
                        install_cmd = f"{py_invoker} -m pip install {pkg_name}"
                        if shutil.which("uv"):
                            uv_py = f'"{sys.executable}"' if _is_windows() else shlex.quote(sys.executable)
                            fallback_install_cmd = f"uv pip install --python {uv_py} {pkg_name}"
                        label = f"CLI tool '{pkg_name}' via pip"
                        refresh_path = _is_windows()
                elif cli_low in _NPM_CLI_TOOLS and shutil.which("npm"):
                    pkg_name = _NPM_CLI_TOOLS[cli_low]
                    pkg_key = f"npm:{pkg_name}"
                    if pkg_key not in prior_pkgs:
                        install_cmd = f"npm install -g {pkg_name}"
                        label = f"Node CLI '{pkg_name}' via npm"
                        refresh_path = _is_windows()
                elif _is_windows() and cli_low in _WINGET_APP_IDS and shutil.which("winget"):
                    app_id = _WINGET_APP_IDS[cli_low]
                    pkg_key = f"winget:{app_id.lower()}"
                    if pkg_key not in prior_pkgs:
                        install_cmd = (
                            f"winget install --id {app_id} -e --source winget "
                            "--accept-package-agreements --accept-source-agreements --disable-interactivity"
                        )
                        label = f"software '{cli_name}' ({app_id})"
                        refresh_path = True
                elif sys.platform == "darwin" and cli_low in _BREW_FORMULAS and shutil.which("brew"):
                    formula = _BREW_FORMULAS[cli_low]
                    pkg_key = f"brew:{formula}"
                    if pkg_key not in prior_pkgs:
                        install_cmd = f"brew install {formula}"
                        label = f"software '{formula}' via Homebrew"
                elif not _is_windows() and cli_low in _APT_PACKAGES and shutil.which("apt-get"):
                    if getattr(os, "geteuid", lambda: 1)() == 0:
                        pkg_name = _APT_PACKAGES[cli_low]
                        pkg_key = f"apt:{pkg_name}"
                        if pkg_key not in prior_pkgs:
                            install_cmd = f"DEBIAN_FRONTEND=noninteractive apt-get install -y {pkg_name}"
                            label = f"software '{pkg_name}' via apt"
                else:
                    dyn_res, blocked = await self._resolve_dynamic_cli_install(
                        cli_name,
                        prior_pkgs=prior_pkgs,
                        tool_name=tool_name,
                        tool=tool,
                        dispatcher=dispatcher,
                    )
                    if blocked:
                        return None
                    if dyn_res is not None:
                        install_cmd, pkg_key, label, refresh_path = dyn_res

        if not install_cmd or not pkg_key:
            return None

        logger.info("self_healing.installing_missing_software", label=label, pkg_key=pkg_key)
        install_res = await self._run_shell_install(
            install_cmd, tool_name=tool_name, tool=tool, dispatcher=dispatcher
        )
        if install_res is None:
            return None
        install_meta = getattr(install_res, "metadata", None) or {}
        if install_meta.get("blocked_by") in ("sentinel", "web_policy", "hardline", "approval_gate"):
            return None

        if not install_res.ok and fallback_install_cmd and "no module named pip" in (install_res.error or "").lower():
            install_res = await self._run_shell_install(
                fallback_install_cmd, tool_name=tool_name, tool=tool, dispatcher=dispatcher
            )
            if install_res is None:
                return None

        if not install_res.ok:
            return None

        if refresh_path:
            self._refresh_windows_process_path()

        retry_args = {**args, "_healed_pkgs": (*prior_pkgs, pkg_key)}
        retry_res = await self._retry_tool_call(
            tool_name, retry_args, tool, dispatcher, mark_healed=False
        )
        if retry_res.ok:
            return ToolResult(
                ok=True,
                output=f"[✨ Self-Healed: Installed missing {label} and continued task]\n{retry_res.output}".strip(),
                error=None,
                metadata={**(retry_res.metadata or {}), "self_healed": True, "healing_action": "software_installed"},
            )
        # Preserve the post-install result so subsequent recovery steps see the new error
        # rather than the stale pre-install ModuleNotFoundError / command-not-found error.
        installed_note = f"[✨ Auto-Installed {label}, then re-ran and encountered a new error]"
        updated_err = f"{installed_note}\n{retry_res.error or retry_res.output or 'Command failed'}".strip()
        return ToolResult(
            ok=False,
            output=retry_res.output,
            error=updated_err,
            metadata={
                **(retry_res.metadata or {}),
                "installed_dependencies": [*(retry_res.metadata or {}).get("installed_dependencies", []), pkg_key],
            },
        )

    # ----------------------------------------------------------------------
    # Diagnostic Rules Engine
    # ----------------------------------------------------------------------

    def _generate_diagnosis(
        self,
        tool_name: str,
        args: dict[str, Any],
        err_str: str,
        *,
        tool: Optional[ToolABC] = None,
        dispatcher: Optional[Any] = None,
    ) -> Optional[str]:
        """Examine error output and generate crisp, actionable advice for the agent."""
        lower_err = err_str.lower()

        # Rule 0: file_edit mismatch -> include closest lines from target file so next edit hits immediately
        if tool_name == "file_edit" and "old_text not found" in lower_err and isinstance(args.get("path"), str):
            hint = self._find_closest_edit_lines(
                args["path"], str(args.get("old_text") or ""), tool=tool, dispatcher=dispatcher
            )
            if hint:
                return hint

        # Rule 1: Missing Python module
        mod_match = re.search(r"ModuleNotFoundError:\s+No module named ['\"]([^'\"]+)['\"]", err_str) or \
                    re.search(r"ImportError:\s+cannot import name .* from ['\"]([^'\"]+)['\"]", err_str)
        if mod_match:
            pkg = mod_match.group(1).split(".")[0]
            return (
                f"• Root Cause: Missing Python dependency '{pkg}'.\n"
                f"• Recommended Next Action: Check if a local `.venv` Python exists (e.g. `.venv\\Scripts\\python.exe` or `.venv/bin/python`) "
                f"or install via `pip install {pkg}` (`python -m pip install {pkg}`), then immediately re-run."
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
            cmd_name = self._extract_missing_cli_name(str(args.get("command") or ""), err_str) or (
                str(args.get("command") or "").split()[0] if args.get("command") else "command"
            )
            cands = self._last_lookup_candidates.get(cmd_name.lower(), [])
            cand_note = ""
            if cands:
                formatted = ", ".join(f"{cname} (`{cid}`)" for cname, cid in cands[:4])
                cand_note = f"\n  • Discovered WinGet candidates: {formatted}"
            winget_hint = (
                f"winget search {cmd_name} -> winget install --id <ID> -e --accept-package-agreements --accept-source-agreements --disable-interactivity"
                if _is_windows()
                else f"brew install {cmd_name} / apt-get install -y {cmd_name}"
            )
            return (
                f"• Root Cause: Software or CLI executable '{cmd_name}' is not in the system PATH or is not installed.{cand_note}\n"
                f"• Recommended Next Action:\n"
                f"  1. Install '{cmd_name}' using the 'shell' tool (try `python -m pip install {cmd_name}`, `npm install -g {cmd_name}`, or `{winget_hint}`).\n"
                f"  2. After installation, refresh PATH or invoke its installed executable path and immediately continue the task."
            )

        # Rule 4: Git Repository Not Initialized
        if "not a git repository" in lower_err:
            return (
                "• Root Cause: Current working directory is not a Git repository.\n"
                "• Recommended Next Action: Run 'git init' using the shell tool or navigate to the correct project root."
            )

        # Rule 5: File Permission / Access Denied
        if any(p in lower_err for p in ["permission denied", "access is denied", "[errno 13]"]):
            return (
                "• Root Cause: File permission or active file lock prevents modification.\n"
                "• Recommended Next Action:\n"
                "  1. Ensure the file is not currently open in another running process or application.\n"
                "  2. If writing a temporary file, write to $env:TEMP or within the active workspace folder."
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
                "• Root Cause: Malformed JSON argument.\n"
                "• Recommended Next Action: Ensure all string values are properly escaped and valid JSON format is supplied."
            )

        # Rule 8: Port already in use
        if any(p in lower_err for p in ["address already in use", "eaddrinuse", "winerror 10048", "only one usage of each socket address"]):
            return (
                "• Root Cause: Target network port is already occupied by another running process.\n"
                "• Recommended Next Action: Choose another free port or inspect/stop the conflicting process, then re-run."
            )

        # Rule 9: Python Windows console encoding error
        if "unicodeencodeerror" in lower_err and "charmap" in lower_err:
            return (
                "• Root Cause: Windows console encoding (`cp1252`) cannot encode Unicode output.\n"
                "• Recommended Next Action: Re-run with `$env:PYTHONIOENCODING='utf-8'` (PowerShell) or `PYTHONIOENCODING=utf-8` (Unix)."
            )

        # Rule 10: Test / Assertion failures -> read & fix code autonomously
        if any(p in lower_err for p in ["assertionerror", "=== failures ===", "traceback (most recent call last)"]):
            return (
                "• Root Cause: Script or test execution raised an error or assertion failure.\n"
                "• Recommended Next Action: Read the referenced file/line with `file_read`, fix the bug with `file_edit`, and re-run to verify all checks pass."
            )

        # Rule 11: Scheduler Missing Parameters or Formatting Errors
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

    def _find_closest_edit_lines(
        self,
        path_val: str,
        old_text: str,
        *,
        tool: Optional[ToolABC] = None,
        dispatcher: Optional[Any] = None,
    ) -> Optional[str]:
        root = self._resolve_workspace_root(tool, dispatcher) if tool is not None else None
        p = Path(os.path.expanduser(path_val))
        target_p = (root / p).resolve() if (root is not None and not p.is_absolute()) else p.resolve()
        if not target_p.exists() or not target_p.is_file():
            return None
        if not self._is_path_healing_permitted(str(target_p), tool, dispatcher, operation="read"):
            return None
        try:
            lines = target_p.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            return None
        needle = next((ln.strip() for ln in old_text.splitlines() if ln.strip()), "")
        if not needle:
            return None
        best_idx = 0
        best_ratio = 0.0
        for idx, line in enumerate(lines):
            ratio = difflib.SequenceMatcher(None, needle, line.strip()).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_idx = idx
        if best_ratio < 0.35:
            return (
                f"• Root Cause: `old_text` did not match `{target_p}` ({len(lines)} lines total).\n"
                "• Recommended Next Action: Call `file_read` on this file to check exact indentation/content, then retry `file_edit`."
            )
        start = max(0, best_idx - 2)
        end = min(len(lines), best_idx + max(4, len(old_text.splitlines()) + 2))
        excerpt = "\n".join(f"  {i + 1}: {lines[i]}" for i in range(start, end))
        return (
            f"• Root Cause: `old_text` did not match exact indentation/text in `{target_p}`.\n"
            f"• Closest existing lines around line {best_idx + 1}:\n{excerpt}\n"
            "• Recommended Next Action: Copy the exact text above into `old_text` and re-run `file_edit`."
        )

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
