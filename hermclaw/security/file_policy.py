"""File access policy engine (`all` | `selected` | `none`).

Centralizes folder/path normalization, shell path extraction, preset folders,
and runtime enforcement across all file tools, patch/pdf/git tools, and
filesystem arguments in SENTINEL & ToolDispatcher.
"""

from __future__ import annotations

import dataclasses
import os
import re
from pathlib import Path
from typing import Any, Iterable, Literal, Optional

import structlog

logger = structlog.get_logger(__name__)

FileAccessMode = Literal["all", "selected", "none"]
FILE_ACCESS_MODES: tuple[str, ...] = ("all", "selected", "none")

FILE_ACCESS_MODE_INFO: dict[str, dict[str, str]] = {
    "all": {
        "label": "All Folders",
        "short": "All Folders",
        "description": "Agent can read and work across all folders on your device (protected system/secret folders stay locked).",
    },
    "selected": {
        "label": "Selected Folders",
        "short": "Selected Folders",
        "description": "Agent can only access folders you explicitly add below (all other folders are blocked).",
    },
    "none": {
        "label": "No Folders",
        "short": "No Folders",
        "description": "Blocks all folder and file access across the system for maximum privacy.",
    },
}

FILE_TOOLS: frozenset[str] = frozenset({
    "file_read",
    "file_write",
    "file_edit",
    "list_dir",
    "grep_search",
    "patch",
    "pdf_read",
    "git",
    "knowledge_vault",
})

_SHELL_FILE_TOOLS: frozenset[str] = frozenset({"shell", "code_exec", "process"})

_SHELL_FILE_OP_RE = re.compile(
    r"(\b(?:Get-Content|Set-Content|Add-Content|Out-File|Get-ChildItem|Remove-Item|"
    r"Copy-Item|Move-Item|New-Item|Test-Path|Select-String|cat|type|head|tail|more|"
    r"ls|dir|tree|find|grep|rg|findstr|rm|del|erase|rmdir|rd|mv|move|cp|copy|mkdir|"
    r"touch|chmod|chown)\b|"
    r"\b(?:open|Path|os\.listdir|os\.scandir|os\.walk|os\.remove|os\.unlink|shutil\.\w+|glob\.\w+)\s*\()",
    re.IGNORECASE,
)

# Extract quoted or unquoted explicit Windows/POSIX/home paths inside shell/code commands
_QUOTED_PATH_RE = re.compile(
    r"""(["'])((?:[A-Za-z]:[\\/][^"']+|~(?:[\\/][^"']*)?|/(?:Users|home|etc|var|opt|tmp|mnt|srv|root)(?:/[^"']*)?))\1"""
)
_UNQUOTED_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9_])((?:[A-Za-z]:[\\/][^\s"'`|&;<>()]+|~(?:[\\/][^\s"'`|&;<>()]+)?|/(?:Users|home|etc|var|opt|tmp|mnt|srv|root)(?:/[^\s"'`|&;<>()]+)?))"""
)


def normalize_folder_token(raw: str) -> str:
    """Normalize a user-entered folder or path string cleanly."""
    clean = str(raw or "").strip().strip('"').strip("'")
    if not clean:
        return ""
    if clean in ("~", "~/"):
        return "~"
    try:
        expanded = os.path.expanduser(clean)
        return str(Path(expanded).resolve())
    except OSError:
        return clean


def normalize_folder_list(raw: Any) -> list[str]:
    """Normalize string/list folder entries into deduplicated folder strings."""
    if raw is None:
        return []
    if isinstance(raw, str):
        # Split on newlines or semicolons/commas (keep spaces in folder paths intact!)
        items = [part.strip() for part in re.split(r"[\r\n;,]+", raw) if part.strip()]
    elif isinstance(raw, Iterable):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        return []

    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = normalize_folder_token(item)
        if not norm:
            continue
        key = norm.lower() if os.name == "nt" else norm
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def extract_shell_file_paths(command_text: str) -> list[str]:
    """Extract explicit filesystem paths referenced inside shell or code strings."""
    text = str(command_text or "")
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    # Mask quoted regions before scanning unquoted paths so spaced paths stay whole
    masked = text
    for m in _QUOTED_PATH_RE.finditer(text):
        p = m.group(2).strip()
        if p and p not in seen:
            seen.add(p)
            found.append(p)
    masked = _QUOTED_PATH_RE.sub(" ", masked)
    for m in _UNQUOTED_PATH_RE.finditer(masked):
        p = m.group(1).strip().rstrip(".,:")
        if p and p not in seen:
            seen.add(p)
            found.append(p)
    return found


def default_folder_presets(workspace_dir: Optional[str] = None) -> list[dict[str, str]]:
    """Return common OS folder shortcuts for one-click selection in Settings."""
    home = Path.home()
    candidates: list[tuple[str, str, Path]] = []
    if workspace_dir:
        candidates.append(("workspace", "Agent Workspace", Path(workspace_dir)))
    candidates.extend([
        ("desktop", "Desktop", home / "Desktop"),
        ("documents", "Documents", home / "Documents"),
        ("downloads", "Downloads", home / "Downloads"),
        ("home", "Home Folder (~)", home),
    ])
    try:
        cwd = Path.cwd().resolve()
        if cwd != home.resolve():
            candidates.append(("cwd", f"Current Project ({cwd.name})", cwd))
    except OSError:
        pass

    presets: list[dict[str, str]] = []
    seen: set[str] = set()
    for pid, label, p in candidates:
        try:
            resolved = str(p.expanduser().resolve())
        except OSError:
            resolved = str(p)
        key = resolved.lower() if os.name == "nt" else resolved
        if key in seen:
            continue
        seen.add(key)
        presets.append({"id": pid, "label": label, "path": resolved})
    return presets


@dataclasses.dataclass
class FileAccessDecision:
    allowed: bool
    mode: str
    reason: str
    matched_folder: Optional[str] = None


class FileAccessPolicy:
    """Runtime evaluator and single source of truth for `tools.file_access`."""

    def __init__(
        self,
        mode: str = "all",
        allowed_folders: Iterable[str] = (),
        workspace_dir: Optional[str] = None,
    ) -> None:
        clean_mode = str(mode or "all").strip().lower()
        if clean_mode not in FILE_ACCESS_MODES:
            clean_mode = "all"
        self.mode: str = clean_mode
        self.allowed_folders: list[str] = normalize_folder_list(list(allowed_folders))
        self.workspace_dir: Optional[str] = str(workspace_dir) if workspace_dir else None
        self.stats: dict[str, int] = {
            "paths_blocked": 0,
            "paths_allowed": 0,
        }
        self._allowed_paths_resolved: list[Path] = self._compile_allowed(self.allowed_folders)

    @staticmethod
    def _compile_allowed(folders: list[str]) -> list[Path]:
        out: list[Path] = []
        for f in folders:
            try:
                out.append(Path(os.path.expanduser(f)).resolve())
            except OSError:
                continue
        return out

    @classmethod
    def from_config(cls, tools_cfg: Any, *, workspace_dir: Optional[str] = None) -> "FileAccessPolicy":
        fa = getattr(tools_cfg, "file_access", None)
        if fa is None:
            return cls(mode="all", allowed_folders=[], workspace_dir=workspace_dir)
        return cls(
            mode=getattr(fa, "mode", "all"),
            allowed_folders=getattr(fa, "allowed_folders", []),
            workspace_dir=workspace_dir,
        )

    def update(
        self,
        *,
        mode: Optional[str] = None,
        allowed_folders: Optional[Iterable[str]] = None,
        workspace_dir: Optional[str] = None,
    ) -> None:
        if mode is not None:
            clean_mode = str(mode).strip().lower()
            if clean_mode not in FILE_ACCESS_MODES:
                raise ValueError(
                    f"Invalid file access mode '{mode}'. Choose one of: {', '.join(FILE_ACCESS_MODES)}."
                )
            self.mode = clean_mode
        if allowed_folders is not None:
            self.allowed_folders = normalize_folder_list(list(allowed_folders))
            self._allowed_paths_resolved = self._compile_allowed(self.allowed_folders)
        if workspace_dir is not None:
            self.workspace_dir = str(workspace_dir)

    def _resolve_target(self, raw_path: str, *, base_dir: Optional[str] = None) -> Path:
        expanded = os.path.expanduser(str(raw_path).strip())
        cand = Path(expanded)
        if cand.is_absolute():
            return cand.resolve()
        anchor = base_dir
        if not anchor and self.mode == "selected" and self.allowed_folders:
            anchor = self.allowed_folders[0]
        if not anchor:
            anchor = self.workspace_dir
        if anchor:
            return (Path(os.path.expanduser(anchor)) / cand).resolve()
        return cand.resolve()

    def check_path(
        self,
        raw_path: str,
        *,
        base_dir: Optional[str] = None,
        record_stats: bool = True,
    ) -> FileAccessDecision:
        if self.mode == "none":
            if record_stats:
                self.stats["paths_blocked"] += 1
            return FileAccessDecision(
                allowed=False,
                mode="none",
                reason="File access is disabled ('No Folders' mode). Allow folders in Doctor & Settings -> File Access Control.",
            )

        try:
            resolved = self._resolve_target(raw_path, base_dir=base_dir)
        except OSError as exc:
            if record_stats:
                self.stats["paths_blocked"] += 1
            return FileAccessDecision(
                allowed=False,
                mode=self.mode,
                reason=f"Invalid filesystem path '{raw_path}': {exc}",
            )

        if self.mode == "all":
            if record_stats:
                self.stats["paths_allowed"] += 1
            return FileAccessDecision(
                allowed=True,
                mode="all",
                reason="Path permitted under 'All Folders' mode.",
                matched_folder="*",
            )

        # mode == "selected"
        if not self._allowed_paths_resolved:
            if record_stats:
                self.stats["paths_blocked"] += 1
            return FileAccessDecision(
                allowed=False,
                mode="selected",
                reason="File Access is set to 'Selected Folders', but no folders are allowed yet. Add folders in Settings.",
            )

        for idx, allowed_root in enumerate(self._allowed_paths_resolved):
            try:
                resolved.relative_to(allowed_root)
                if record_stats:
                    self.stats["paths_allowed"] += 1
                matched = self.allowed_folders[idx] if idx < len(self.allowed_folders) else str(allowed_root)
                return FileAccessDecision(
                    allowed=True,
                    mode="selected",
                    reason=f"Path '{resolved}' is inside allowed folder '{matched}'.",
                    matched_folder=matched,
                )
            except ValueError:
                continue

        if record_stats:
            self.stats["paths_blocked"] += 1
        return FileAccessDecision(
            allowed=False,
            mode="selected",
            reason=(
                f"Blocked by 'Selected Folders' file access policy: '{resolved}' is outside your allowed folders "
                f"({', '.join(self.allowed_folders)})."
            ),
        )

    def check_tool_call(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        extracted_paths: Optional[list[str]] = None,
        base_dir: Optional[str] = None,
        record_stats: bool = True,
    ) -> FileAccessDecision:
        """Evaluate a tool invocation against the active File Access Policy."""
        if self.mode == "all":
            return FileAccessDecision(allowed=True, mode="all", reason="Permitted under 'All Folders' mode.", matched_folder="*")

        paths = list(extracted_paths or [])
        if self.mode == "none":
            if tool_name in FILE_TOOLS or paths:
                if record_stats:
                    self.stats["paths_blocked"] += 1
                return FileAccessDecision(
                    allowed=False,
                    mode="none",
                    reason=f"Tool '{tool_name}' blocked: File Access Mode is set to 'No Folders'.",
                )
            if tool_name in _SHELL_FILE_TOOLS:
                cmd_text = "\n".join(str(v) for v in args.values() if isinstance(v, str))
                if _SHELL_FILE_OP_RE.search(cmd_text) or extract_shell_file_paths(cmd_text):
                    if record_stats:
                        self.stats["paths_blocked"] += 1
                    return FileAccessDecision(
                        allowed=False,
                        mode="none",
                        reason="File/folder commands are blocked while File Access Mode is set to 'No Folders'.",
                    )
            return FileAccessDecision(allowed=True, mode="none", reason="Non-file command permitted.")

        # mode == "selected"
        if paths:
            for p in paths:
                dec = self.check_path(p, base_dir=base_dir, record_stats=record_stats)
                if not dec.allowed:
                    return dec
        elif tool_name in FILE_TOOLS:
            # Tools like `git` or `list_dir` without an explicit path operate on workspace/cwd
            default_target = base_dir or (self.allowed_folders[0] if self.allowed_folders else self.workspace_dir or ".")
            dec = self.check_path(default_target, base_dir=base_dir, record_stats=record_stats)
            if not dec.allowed:
                return dec

        if tool_name in _SHELL_FILE_TOOLS:
            cmd_text = "\n".join(str(v) for v in args.values() if isinstance(v, str))
            for sp in extract_shell_file_paths(cmd_text):
                dec = self.check_path(sp, base_dir=base_dir, record_stats=record_stats)
                if not dec.allowed:
                    return dec

        return FileAccessDecision(allowed=True, mode="selected", reason="Permitted within Selected Folders.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "allowed_folders": list(self.allowed_folders),
            "mode_info": FILE_ACCESS_MODE_INFO,
            "presets": default_folder_presets(self.workspace_dir),
            "stats": dict(self.stats),
        }
