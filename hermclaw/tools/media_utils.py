"""Shared media path extraction, validation, and sanitization helpers.

Used across tools, agent turns, channel adapters (Telegram/Discord/Slack),
and Dashboard chat persistence/streaming to turn generated screenshots and
images into validated, non-sensitive local file attachments.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable, Optional

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
ALL_VISUAL_EXTENSIONS: frozenset[str] = IMAGE_EXTENSIONS | {".svg"}
AUDIO_EXTENSIONS: frozenset[str] = frozenset({".ogg", ".oga", ".mp3", ".wav", ".m4a", ".webm", ".flac", ".aac", ".opus"})
DOCUMENT_EXTENSIONS: frozenset[str] = frozenset({
    ".pdf", ".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".docx", ".xlsx", ".pptx", ".log",
})
ALLOWED_INBOUND_EXTENSIONS: frozenset[str] = IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | DOCUMENT_EXTENSIONS
TEXT_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".log"})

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


def resolve_safe_attachment_file(
    raw_path: Any,
    *,
    allowed_extensions: frozenset[str] = ALLOWED_INBOUND_EXTENSIONS,
) -> Path | None:
    """Resolve *raw_path* to an existing, non-protected local attachment matching *allowed_extensions*."""
    if not raw_path or not isinstance(raw_path, (str, Path)):
        return None
    clean = str(raw_path).strip().strip('"').strip("'").strip("`")
    if not clean or clean.startswith(("http://", "https://", "data:", "file://")):
        return None
    try:
        resolved = Path(os.path.expanduser(clean)).resolve()
    except OSError:
        return None
    if resolved.suffix.lower() not in allowed_extensions:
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


def resolve_safe_media_file(raw_path: Any, *, allow_svg: bool = True) -> Path | None:
    """Resolve *raw_path* to an existing, non-protected visual media file, or return None."""
    allowed_exts = ALL_VISUAL_EXTENSIONS if allow_svg else IMAGE_EXTENSIONS
    return resolve_safe_attachment_file(raw_path, allowed_extensions=allowed_exts)


def classify_attachment_kind(path: Path) -> str:
    """Return 'image', 'audio', or 'document' for a resolved attachment path."""
    ext = path.suffix.lower()
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in DOCUMENT_EXTENSIONS:
        return "document"
    return "image"


def build_inbox_attachment_path(
    channel_name: str,
    chat_id: Any,
    suffix: str,
    *,
    home_dir: Optional[Path] = None,
) -> Path:
    """Create and return a safe unique destination path under `<home>/inbox/<channel_name>/`."""
    import uuid

    base_home = Path(home_dir) if home_dir is not None else Path.home() / ".hermclaw"
    safe_channel = re.sub(r"[^A-Za-z0-9_-]", "_", str(channel_name or "channel"))[:24] or "channel"
    safe_chat = re.sub(r"[^A-Za-z0-9_-]", "_", str(chat_id or "chat"))[:32] or "chat"
    clean_ext = suffix.lower() if suffix and suffix.startswith(".") else f".{suffix.lower().lstrip('.') or 'bin'}"
    inbox_dir = base_home / "inbox" / safe_channel
    inbox_dir.mkdir(parents=True, exist_ok=True)
    return inbox_dir / f"{safe_channel[:2]}_{safe_chat}_{uuid.uuid4().hex[:10]}{clean_ext}"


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


_RECENT_MEDIA_REF_RE = re.compile(
    r"\b(wallpaper|background|image|photo|picture|pic|resize|crop|rotate|edit|set\s+it|use\s+it|"
    r"voice|audio|recording|pdf|document|doc|file|attachment|summarize|transcribe|read|analyze|extract|"
    r"this|that|it)\b",
    re.IGNORECASE,
)


def _format_attached_prompt_sections(
    channel_name: str,
    paths: list[str],
    *,
    transcripts: Optional[list[tuple[str, str]]] = None,
    doc_previews: Optional[list[tuple[str, str]]] = None,
) -> str:
    """Render concise structured attachment context appended to a channel user message."""
    images: list[str] = []
    audios: list[str] = []
    docs: list[str] = []
    for s_path in paths:
        kind = classify_attachment_kind(Path(s_path))
        if kind == "audio":
            audios.append(s_path)
        elif kind == "document":
            docs.append(s_path)
        else:
            images.append(s_path)

    blocks: list[str] = []
    if images:
        blocks.append(f"[Attached local image file(s) from {channel_name}: {', '.join(images)}]")
    if audios:
        blocks.append(f"[Attached local audio file(s) from {channel_name}: {', '.join(audios)}]")
    if transcripts:
        for fname, txt in transcripts:
            blocks.append(f"[Transcribed audio ({fname})]:\n{txt}")
    if docs:
        blocks.append(
            f"[Attached local document file(s) from {channel_name}: {', '.join(docs)} "
            "(use pdf_read or file_read for full text)]"
        )
    if doc_previews:
        for fname, preview in doc_previews:
            blocks.append(f"[Document excerpt ({fname})]:\n{preview}")
    return "\n".join(blocks)


def _extract_document_preview_sync(doc_path: Path, max_chars: int = 1200) -> Optional[str]:
    """Best-effort compact excerpt of an inbound text or PDF document."""
    ext = doc_path.suffix.lower()
    if ext in TEXT_PREVIEW_EXTENSIONS:
        try:
            raw = doc_path.read_text(encoding="utf-8", errors="replace").strip()
            if not raw:
                return None
            return raw[:max_chars] + ("..." if len(raw) > max_chars else "")
        except OSError:
            return None
    if ext == ".pdf":
        try:
            import fitz  # PyMuPDF

            doc = fitz.open(str(doc_path))
            try:
                chunks: list[str] = []
                total = 0
                for page in doc[:4]:
                    txt = str(page.get_text() or "").strip()
                    if not txt:
                        continue
                    chunks.append(txt)
                    total += len(txt)
                    if total >= max_chars:
                        break
                joined = "\n\n".join(chunks).strip()
                if joined:
                    return joined[:max_chars] + ("..." if len(joined) > max_chars else "")
            finally:
                doc.close()
        except Exception:
            return None
    return None


def prepare_inbound_channel_prompt(
    channel_name: str,
    raw_text: str,
    msg_media_paths: Iterable[Any],
    session_key: Any,
    recent_media_store: dict[Any, dict[str, Any]],
) -> tuple[Optional[str], Optional[str]]:
    """Resolve inbound channel attachments and build the agent prompt text.

    Returns ``(prompt_for_agent, direct_ack_reply)``.
    If ``direct_ack_reply`` is non-None (attachment arrived with no caption/instruction),
    callers should send it directly and remember the file for the next message.
    """
    valid_new: list[str] = []
    for rp in msg_media_paths or ():
        resolved = resolve_safe_attachment_file(rp)
        if resolved is not None:
            s_path = str(resolved)
            if s_path not in valid_new:
                valid_new.append(s_path)

    clean_text = (raw_text or "").strip()
    if valid_new:
        if not clean_text:
            recent_media_store[session_key] = {"paths": valid_new, "consumed": False}
            names = ", ".join(Path(p).name for p in valid_new)
            kinds = {classify_attachment_kind(Path(p)) for p in valid_new}
            if kinds == {"document"}:
                ack = (
                    f"📄 Received document ({names}). Send your instruction next "
                    '(for example: "summarize this" or "extract key points").'
                )
            elif kinds == {"audio"}:
                ack = (
                    f"🎙️ Received audio ({names}). Send your instruction next "
                    '(for example: "transcribe this" or "reply to this").'
                )
            else:
                ack = (
                    f"📥 Received image ({names}). Send your instruction next "
                    '(for example: "set it as wallpaper" or "describe this image").'
                )
            return None, ack
        recent_media_store[session_key] = {"paths": valid_new, "consumed": True}
        attached_block = _format_attached_prompt_sections(channel_name, valid_new)
        prompt = f"{clean_text}\n\n{attached_block}"
        return prompt, None

    if not clean_text:
        return None, None

    entry = recent_media_store.get(session_key)
    if entry and isinstance(entry, dict):
        recent_paths = [
            str(r)
            for p in (entry.get("paths") or [])
            if (r := resolve_safe_attachment_file(p)) is not None
        ]
        if recent_paths and (not entry.get("consumed") or _RECENT_MEDIA_REF_RE.search(clean_text)):
            entry["consumed"] = True
            attached_block = _format_attached_prompt_sections(channel_name, recent_paths)
            prompt = f"{clean_text}\n\n{attached_block}"
            return prompt, None

    return clean_text, None


async def async_prepare_inbound_channel_prompt(
    channel_name: str,
    raw_text: str,
    msg_media_paths: Iterable[Any],
    session_key: Any,
    recent_media_store: dict[Any, dict[str, Any]],
) -> tuple[Optional[str], Optional[str]]:
    """Async variant supporting voice-note STT transcription and document excerpt extraction.

    When an inbound voice note / audio arrives without text and STT succeeds, the
    transcribed speech becomes the user prompt immediately (no extra reply needed).
    """
    valid_new: list[str] = []
    for rp in msg_media_paths or ():
        resolved = resolve_safe_attachment_file(rp)
        if resolved is not None:
            s_path = str(resolved)
            if s_path not in valid_new:
                valid_new.append(s_path)

    clean_text = (raw_text or "").strip()
    transcripts: list[tuple[str, str]] = []
    doc_previews: list[tuple[str, str]] = []

    target_paths = list(valid_new)
    if not target_paths and clean_text:
        entry = recent_media_store.get(session_key)
        if entry and isinstance(entry, dict):
            recent_paths = [
                str(r)
                for p in (entry.get("paths") or [])
                if (r := resolve_safe_attachment_file(p)) is not None
            ]
            if recent_paths and (not entry.get("consumed") or _RECENT_MEDIA_REF_RE.search(clean_text)):
                entry["consumed"] = True
                target_paths = recent_paths
                # Preserve existing transcripts/previews cached during step-1 ack if any
                for p_str in target_paths:
                    p_obj = Path(p_str)
                    if classify_attachment_kind(p_obj) == "document":
                        prev = _extract_document_preview_sync(p_obj)
                        if prev:
                            doc_previews.append((p_obj.name, prev))
                attached_block = _format_attached_prompt_sections(
                    channel_name, target_paths, doc_previews=doc_previews or None,
                )
                return f"{clean_text}\n\n{attached_block}", None
        return clean_text, None

    if not target_paths and not clean_text:
        return None, None

    # Attempt STT on audio attachments and compact previews on document attachments
    for p_str in target_paths:
        p_obj = Path(p_str)
        kind = classify_attachment_kind(p_obj)
        if kind == "audio":
            try:
                from hermclaw.body.voice_pipeline import AudioTranscriber

                res = await AudioTranscriber().transcribe_bytes(p_obj.read_bytes(), filename=p_obj.name)
                if res.ok and (res.text or "").strip():
                    transcripts.append((p_obj.name, res.text.strip()))
            except Exception:
                pass
        elif kind == "document":
            prev = _extract_document_preview_sync(p_obj)
            if prev:
                doc_previews.append((p_obj.name, prev))

    if not clean_text:
        if transcripts:
            # Voice message with live transcription -> run immediately as a natural spoken prompt!
            recent_media_store[session_key] = {"paths": target_paths, "consumed": True}
            spoken = "\n".join(txt for _, txt in transcripts).strip()
            attached_block = _format_attached_prompt_sections(
                channel_name, target_paths, transcripts=transcripts, doc_previews=doc_previews or None,
            )
            return f"{spoken}\n\n{attached_block}", None
        # No caption and no STT transcript (image, document without prompt, or audio without STT)
        return prepare_inbound_channel_prompt(
            channel_name, raw_text, target_paths, session_key, recent_media_store
        )

    recent_media_store[session_key] = {"paths": target_paths, "consumed": True}
    attached_block = _format_attached_prompt_sections(
        channel_name,
        target_paths,
        transcripts=transcripts or None,
        doc_previews=doc_previews or None,
    )
    return f"{clean_text}\n\n{attached_block}", None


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
