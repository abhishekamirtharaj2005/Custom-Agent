"""Shared media path extraction, validation, and sanitization helpers.

Used across tools, agent turns, channel adapters (Telegram/Discord/Slack),
and Dashboard chat persistence/streaming to turn generated screenshots and
images into validated, non-sensitive local file attachments.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
ALL_VISUAL_EXTENSIONS: frozenset[str] = IMAGE_EXTENSIONS | {".svg"}

SCREENSHOT_INTENT_RE = re.compile(
    r"\b(screenshot|screen\s*shot|capture\s+(?:the\s+|my\s+)?(?:screen|display|monitor|desktop|window)|"
    r"snap\s*(?:shot)?|display\s+(?:picture|photo|image)|send\s+.*\b(?:screen|display|screenshot|picture|photo|image)\b|"
    r"show\s+(?:me\s+)?(?:the\s+|my\s+)?(?:screen|display|desktop))\b",
    re.IGNORECASE,
)

# Explicit markers + quoted/unquoted local image paths in tool outputs or assistant replies
_EXPLICIT_MEDIA_TAG_RE = re.compile(r"\[\[MEDIA:([^\]\r\n]+)\]\]")
_QUOTED_IMAGE_PATH_RE = re.compile(
    r"""(["'`])((?:[A-Za-z]:[\\/][^"'`\r\n]+|~[\\/][^"'`\r\n]+|/[^"'`\r\n]+)\.(?:png|jpe?g|webp|gif|bmp|svg))\1""",
    re.IGNORECASE,
)
_UNQUOTED_IMAGE_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9_])((?:[A-Za-z]:[\\/][^\s"'`<>|\r\n()]+|~[\\/][^\s"'`<>|\r\n()]+|/(?:Users|home|tmp|var|mnt|opt|srv|root)[^\s"'`<>|\r\n()]*)\.(?:png|jpe?g|webp|gif|bmp|svg))""",
    re.IGNORECASE,
)

_SENSITIVE_FILENAMES: frozenset[str] = frozenset({
    ".env",
    ".sentinel_key",
    "sentinel.db",
    "sentinel.db-wal",
    "sentinel.db-shm",
    "audit.db",
    "audit.db-wal",
    "audit.db-shm",
})


def resolve_safe_media_file(raw_path: Any, *, allow_svg: bool = True) -> Path | None:
    """Resolve *raw_path* to an existing, non-protected visual media file, or return None."""
    if not raw_path or not isinstance(raw_path, (str, Path)):
        return None
    clean = str(raw_path).strip().strip('"').strip("'").strip("`")
    if not clean or clean.startswith(("http://", "https://", "data:", "file://")):
        return None
    try:
        resolved = Path(os.path.expanduser(clean)).resolve()
    except OSError:
        return None
    allowed_exts = ALL_VISUAL_EXTENSIONS if allow_svg else IMAGE_EXTENSIONS
    if resolved.suffix.lower() not in allowed_exts:
        return None
    if not resolved.is_file():
        return None
    if resolved.name.lower() in _SENSITIVE_FILENAMES:
        return None

    try:
        from hermclaw.sentinel.permissions import is_protected_path

        protected, _ = is_protected_path(str(resolved))
        if protected:
            return None
    except Exception:
        pass
    return resolved


def extract_image_paths_from_text(text: str, *, allow_svg: bool = True) -> list[str]:
    """Find existing, non-protected image file paths referenced in *text*."""
    if not text:
        return []
    candidates: list[str] = []
    for pat in (_EXPLICIT_MEDIA_TAG_RE, _QUOTED_IMAGE_PATH_RE, _UNQUOTED_IMAGE_PATH_RE):
        for match in pat.finditer(text):
            raw_cand = match.group(2) if pat is _QUOTED_IMAGE_PATH_RE else match.group(1)
            candidates.append(raw_cand)

    found: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        resolved = resolve_safe_media_file(cand, allow_svg=allow_svg)
        if resolved is None:
            continue
        key = str(resolved).lower() if os.name == "nt" else str(resolved)
        if key not in seen:
            seen.add(key)
            found.append(str(resolved))
    return found


def collect_turn_media_paths(
    *,
    user_message: str = "",
    tool_records: Iterable[Any] = (),
    texts: Iterable[str] = (),
    max_items: int = 6,
) -> list[str]:
    """Aggregate deduplicated safe media file paths generated or cited in a turn."""
    ordered: list[str] = []
    passive_screenshots: list[str] = []
    seen: set[str] = set()

    def _add(raw_cand: Any, *, passive: bool = False) -> None:
        resolved = resolve_safe_media_file(raw_cand, allow_svg=True)
        if resolved is None:
            return
        key = str(resolved).lower() if os.name == "nt" else str(resolved)
        if passive:
            if key not in seen:
                passive_screenshots.append(str(resolved))
            return
        if key not in seen and len(ordered) < max_items:
            seen.add(key)
            ordered.append(str(resolved))

    for rec in tool_records:
        res = getattr(rec, "result", None)
        if res is None or not getattr(res, "ok", True):
            continue
        meta = getattr(res, "metadata", None) or {}
        if isinstance(meta, dict):
            is_passive = bool(meta.get("passive_screenshot"))
            explicit_list = meta.get("media_paths")
            if isinstance(explicit_list, (list, tuple)):
                for item in explicit_list:
                    _add(item, passive=is_passive)
            for k in ("media_path", "image_path"):
                if meta.get(k):
                    _add(meta.get(k), passive=is_passive)
            for k in ("screenshot_path", "screenshot", "path"):
                if meta.get(k):
                    _add(meta.get(k), passive=is_passive)
        out_txt = str(getattr(res, "output", "") or "")
        if not (isinstance(meta, dict) and meta.get("passive_screenshot")):
            for found_path in extract_image_paths_from_text(out_txt):
                _add(found_path)

    for txt in texts:
        for found_path in extract_image_paths_from_text(str(txt or "")):
            _add(found_path)

    # Promote passive `see_screen` snapshot only if user asked for a screenshot/display view
    if not ordered and passive_screenshots and SCREENSHOT_INTENT_RE.search(user_message or ""):
        for ps in passive_screenshots:
            _add(ps, passive=False)

    return ordered[:max_items]
