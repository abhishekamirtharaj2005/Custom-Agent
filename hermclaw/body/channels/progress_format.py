"""Human-readable tool status formatters shared across live channel progress streams."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def format_tool_activity_label(tool_name: str, args: dict[str, Any]) -> str:
    """Format a concise, non-noisy status line for a tool call."""
    name = str(tool_name or "tool")
    if name == "shell":
        cmd = " ".join(str(args.get("command") or "").split())
        if len(cmd) > 48:
            cmd = cmd[:45] + "..."
        return f"shell: {cmd}" if cmd else "shell"
    if name in ("web_search", "exa_search", "tavily_search"):
        q = " ".join(str(args.get("query") or "").split())[:42]
        return f"web search ({q})" if q else "web search"
    if name in ("url_read", "browser", "browser_vision", "firecrawl_scrape"):
        url = str(args.get("url") or "")[:44]
        return f"{name} ({url})" if url else name
    if name in ("file_read", "file_write", "file_edit", "pdf_read", "transcribe"):
        raw_p = str(args.get("path") or args.get("file_path") or "").strip()
        short = Path(raw_p).name if raw_p else ""
        return f"{name} ({short})" if short else name
    if name == "computer":
        act = str(args.get("action") or "").strip()
        return f"desktop ({act})" if act else "desktop"
    if name == "delegate":
        return "delegate subtask"
    return name
