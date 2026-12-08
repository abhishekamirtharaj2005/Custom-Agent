"""Shared helpers for generating valid agentskills.io SKILL.md frontmatter."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from hermclaw.skills.loader import MAX_DESCRIPTION_LEN, NAME_PATTERN

_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---(?:\r?\n|\Z)", re.DOTALL)


def slugify_skill_name(raw_name: str, default: str = "custom-skill", max_len: int = 64) -> str:
    """Convert an arbitrary string into a valid kebab-case agentskills.io name."""
    slug = re.sub(r"[^a-z0-9]+", "-", raw_name.strip().lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or default


def is_valid_skill_name(name: str) -> bool:
    """Return True if *name* satisfies the agentskills.io naming pattern."""
    return bool(name) and len(name) <= 64 and bool(NAME_PATTERN.match(name))


def is_skill_md_path(path: Path) -> bool:
    """Return True if *path* is a SKILL.md inside a .../skills/<name>/ directory."""
    return path.name == "SKILL.md" and path.parent.parent.name == "skills"


def sanitize_frontmatter_text(text: str) -> str:
    """Remove disallowed angle brackets and collapse whitespace for frontmatter fields."""
    cleaned = text.replace("<", "").replace(">", "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _sanitize_yaml_value(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_frontmatter_text(value)
    if isinstance(value, dict):
        return {sanitize_frontmatter_text(str(k)): _sanitize_yaml_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_yaml_value(item) for item in value]
    return value


def render_skill_frontmatter(
    *,
    name: str,
    description: str,
    metadata: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """Serialize validated YAML frontmatter wrapped in `---` delimiters."""
    safe_name = name.strip() if is_valid_skill_name(name.strip()) else slugify_skill_name(name)
    safe_desc = sanitize_frontmatter_text(description) or f"Workflow instructions for {safe_name}."
    if len(safe_desc) > MAX_DESCRIPTION_LEN:
        safe_desc = safe_desc[: MAX_DESCRIPTION_LEN - 3].rstrip() + "..."

    payload: dict[str, Any] = {
        "name": safe_name,
        "description": safe_desc,
    }
    if extra:
        for key, val in extra.items():
            clean_key = sanitize_frontmatter_text(str(key))
            if clean_key not in {"name", "description", "metadata"}:
                payload[clean_key] = _sanitize_yaml_value(val)
    if metadata is not None:
        payload["metadata"] = _sanitize_yaml_value(metadata)

    dumped = yaml.safe_dump(
        payload,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=4096,
    ).strip()
    return f"---\n{dumped}\n---\n"


def _clean_markdown_inline(text: str) -> str:
    cleaned = re.sub(r"[`*_]+", "", text)
    return sanitize_frontmatter_text(cleaned)


def extract_description_from_markdown(body: str, skill_name: str) -> str:
    """Derive a concise one-line skill description from Markdown content."""
    in_fence = False
    first_heading = ""
    first_fallback = ""

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or line == "---":
            continue

        if line.startswith("#"):
            if not first_heading:
                heading = re.sub(r"^#+\s*", "", line)
                heading = re.sub(r"^Skill:\s*", "", heading, flags=re.IGNORECASE)
                first_heading = _clean_markdown_inline(heading)
            continue

        if re.match(r"^(?:[-*+]|\d+[.)]|>)\s+", line):
            if not first_fallback:
                item = re.sub(r"^(?:[-*+]|\d+[.)]|>)\s+", "", line)
                first_fallback = _clean_markdown_inline(item)
            continue

        prose = _clean_markdown_inline(line)
        if prose:
            return prose

    return first_heading or first_fallback or f"Skill instructions for {skill_name}."


def ensure_skill_frontmatter(
    content: str,
    *,
    skill_dir_name: str,
    fallback_description: str = "",
) -> str:
    """Ensure SKILL.md content starts with a valid YAML frontmatter block."""
    trimmed = content.lstrip("\ufeff\r\n \t")
    if _FRONTMATTER_RE.match(trimmed):
        return trimmed if trimmed != content else content

    skill_name = (
        skill_dir_name if is_valid_skill_name(skill_dir_name) else slugify_skill_name(skill_dir_name)
    )
    description = (
        sanitize_frontmatter_text(fallback_description)
        or extract_description_from_markdown(trimmed, skill_name)
    )
    frontmatter = render_skill_frontmatter(name=skill_name, description=description)
    body = content.lstrip("\ufeff\r\n")
    return f"{frontmatter}\n{body}" if body else frontmatter
