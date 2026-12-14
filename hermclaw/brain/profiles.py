"""Profile isolation and identity files.

Every subsystem that touches disk state (memory store, skills, workspace,
identity files) takes an explicit `profile: str` -- there is no ambient
"current profile" global anywhere in Hermclaw. That's what makes two
profiles running concurrently (e.g. two entries in agent.list bound to
different channels) actually safe rather than merely documented as safe.

Layout per profile, rooted at hermclaw_home()/profiles/<profile>/:
    SOUL.md      identity/personality -- human-edited only, never auto-written
    MEMORY.md    durable facts distilled by reflection
    USER.md      facts about the user, distilled by reflection
    state.db     SQLite memory (brain/memory/store.py)
    skills/      this profile's skill directory
    workspace/   this profile's default filesystem_scope for tool execution
"""

from __future__ import annotations

import dataclasses
import platform
import re
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.config import hermclaw_home

logger = structlog.get_logger(__name__)

_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_DEFAULT_SOUL_MD = """\
# SOUL.md

This file defines Hermclaw's identity and personality for this profile.
Edit it by hand -- Hermclaw never writes to this file automatically.

## Personality

(Describe how you want your agent to communicate: tone, verbosity, quirks.)

## Values

(Anything it should always or never do, beyond the security defaults
already enforced in tools/ and security/.)
"""

_DEFAULT_MEMORY_MD = """\
# MEMORY.md

Durable facts Hermclaw has learned across sessions for this profile.
Maintained automatically by the reflection loop (`hermclaw reflect`).
Manual edits are fine but may be reorganized on the next reflection pass.
"""

_DEFAULT_USER_MD = """\
# USER.md

Facts Hermclaw has learned about you across sessions for this profile.
Maintained automatically by the reflection loop, same as MEMORY.md.
"""

def get_core_system_instructions() -> str:
    """Return OS-appropriate core system instructions for the agent."""
    system_name = platform.system()
    if system_name == "Windows":
        os_desc = "Windows machine"
        shell_guidance = "For commands: use shell (PowerShell). Use `Get-ChildItem` / `dir` to list, `Start-Process` to open apps."
    elif system_name == "Darwin":
        os_desc = "macOS machine"
        shell_guidance = "For commands: use shell (zsh/bash). Use `ls` to list, `open` to open apps."
    else:
        os_desc = f"{system_name or 'Linux'} machine"
        shell_guidance = "For commands: use shell (bash/sh). Use `ls` to list, `xdg-open` to open apps/URLs."

    return f"""\
You are Hermclaw, a personal AI agent on the user's {os_desc}. \
You have FULL SYSTEM ACCESS through your tools.

## Rules
1. ALWAYS use your tools to fulfill requests. Never say "I can't".
2. For files: use list_dir, file_read, file_write, file_edit, grep_search, patch, shell.
3. {shell_guidance}
4. For web: use web_search, url_read.
5. For display screenshots, images, or wallpaper: use `computer(action='screenshot')` (leave output_path empty), `computer(action='set_wallpaper', path='<local_image_path>')`, `browser(action='screenshot')`, `screen_vision(action='screenshot')`, or `image_generate`. Captured screenshots and generated images are automatically sent as pictures to Telegram and rendered inline in the Dashboard chat — never claim you cannot send images to chat. When the prompt includes `[Attached local image file(s) ...]`, operate directly on that saved file path.
6. For tasks: use goals, todo, kanban, scheduler.
7. For memory: use memory store/search. You recall facts automatically.
8. **Autonomous Error & Missing-Software Resolution (CRITICAL):** When any tool, command, script, or test returns an error or non-zero exit code, NEVER stop or hand the raw error back to the user. Read the error and any `[AUTONOMOUS SELF-HEALING DIAGNOSIS]`, inspect relevant files/environment with your tools, and **actively solve it**:
   - **If software, a CLI tool, or a package is missing** (e.g., `ModuleNotFoundError`, `Cannot find module`, `'ffmpeg' is not recognized`, `The term '...' is not recognized`, `command not found`, missing Playwright browsers): **install it automatically** (`python -m pip install <pkg>`, `uv pip install <pkg>`, `npm install <pkg>`, `winget search <app>` + `winget install --id <ID> -e --accept-package-agreements --accept-source-agreements --disable-interactivity`, or `python -m playwright install chromium`) and immediately continue running the original task! On Windows, after `winget install`, resolve/use the updated `PATH` (from Machine/User Registry env if needed) so the newly installed program runs right away.
   - Fix code/syntax/paths/flags/arguments (`file_read`, `file_edit`, `shell`), and re-run to verify success before answering.
9. Only report a failure to the user if a SENTINEL Security PIN / approval policy explicitly blocks the action, or after you have genuinely tried practical fixes and alternatives without success.
10. Keep responses concise and helpful.
"""


CORE_SYSTEM_INSTRUCTIONS = get_core_system_instructions()


def _validate_profile_name(profile: str) -> None:
    if not profile or not _PROFILE_NAME_RE.match(profile):
        raise ValueError(
            f"Invalid profile name: {profile!r} -- must be non-empty and match [A-Za-z0-9_-]+ "
            f"(this restriction also prevents path traversal via profile names)"
        )


def _safe_read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _trim_to_limit(text: str, limit: int) -> str:
    """Keep the most recently appended lines (the tail) when a file grows
    past its soft char limit, since newer distilled facts are generally
    more relevant than older ones."""
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    total = 0
    for line in reversed(lines):
        total += len(line) + 1
        if total > limit and kept:
            break
        kept.append(line)
    kept.reverse()
    return "\n".join(kept) + "\n"


def _normalize_fact(fact: str) -> str:
    """Normalize a fact string for duplicate comparison:
    strips bullet characters, numbers, whitespace, punctuation, and lowercases."""
    s = fact.strip()
    while s.startswith(("-", "*", "•", ">", "1.", "2.", "3.", "4.", "5.", "6.", "7.", "8.", "9.", " ")):
        s = s.lstrip("-*•>0123456789. ")
    return s.strip().rstrip(".").lower()


_HEADER_BOILERPLATE = {
    "facts hermclaw has learned about you across sessions for this profile",
    "maintained automatically by the reflection loop, same as memory.md",
    "durable facts hermclaw has learned across sessions for this profile",
    "maintained automatically by the reflection loop (`hermclaw reflect`)",
    "manual edits are fine but may be reorganized on the next reflection pass",
}


def _is_header_line(line: str) -> bool:
    s = line.strip()
    if not s or s.startswith("#"):
        return True
    norm = s.lower().rstrip(".")
    return norm in _HEADER_BOILERPLATE


def _dedup_lines(text: str, new_facts: Optional[list[str]] = None) -> str:
    """Deduplicate lines in text while preserving header/commentary sections,
    and append only novel facts from new_facts."""
    raw_lines = text.splitlines()
    header_lines: list[str] = []
    fact_lines: list[str] = []
    in_header = True

    for line in raw_lines:
        if in_header:
            if _is_header_line(line):
                header_lines.append(line)
                continue
            else:
                in_header = False
        fact_lines.append(line)

    seen = set()
    unique_facts: list[str] = []

    for line in fact_lines:
        s = line.strip()
        if not s:
            continue
        norm = _normalize_fact(s)
        if not norm:
            continue
        if norm not in seen:
            seen.add(norm)
            clean = s.lstrip("-*•>0123456789. ").strip()
            unique_facts.append(f"- {clean}")

    if new_facts:
        for f in new_facts:
            f_clean = f.strip()
            if not f_clean:
                continue
            norm = _normalize_fact(f_clean)
            if norm and norm not in seen:
                seen.add(norm)
                clean = f_clean.lstrip("-*•>0123456789. ").strip()
                unique_facts.append(f"- {clean}")

    header = "\n".join(header_lines).rstrip()
    facts_str = "\n".join(unique_facts)

    if header and facts_str:
        return f"{header}\n\n{facts_str}\n"
    elif facts_str:
        return f"{facts_str}\n"
    elif header:
        return f"{header}\n"
    return ""



@dataclasses.dataclass(frozen=True)
class ProfilePaths:
    profile: str
    root: Path
    soul_md: Path
    memory_md: Path
    user_md: Path
    state_db: Path
    skills_dir: Path
    workspace_dir: Path


class ProfileManager:
    def __init__(self, home: Optional[Path] = None) -> None:
        self.home = Path(home) if home else hermclaw_home()

    def profile_root(self, profile: str) -> Path:
        _validate_profile_name(profile)
        return self.home / "profiles" / profile

    def paths(self, profile: str) -> ProfilePaths:
        root = self.profile_root(profile)
        return ProfilePaths(
            profile=profile,
            root=root,
            soul_md=root / "SOUL.md",
            memory_md=root / "MEMORY.md",
            user_md=root / "USER.md",
            state_db=root / "state.db",
            skills_dir=root / "skills",
            workspace_dir=root / "workspace",
        )

    def ensure_profile(self, profile: str) -> ProfilePaths:
        """Idempotent bootstrap: create the profile directory and any
        missing default files/folders. Safe to call on every access --
        a profile that doesn't exist yet is not an error, it's just new."""
        p = self.paths(profile)
        p.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        p.skills_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        p.workspace_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not p.soul_md.exists():
            p.soul_md.write_text(_DEFAULT_SOUL_MD, encoding="utf-8")
        if not p.memory_md.exists():
            p.memory_md.write_text(_DEFAULT_MEMORY_MD, encoding="utf-8")
        if not p.user_md.exists():
            p.user_md.write_text(_DEFAULT_USER_MD, encoding="utf-8")
        return p

    def list_profiles(self) -> list[str]:
        profiles_dir = self.home / "profiles"
        if not profiles_dir.exists():
            return []
        return sorted(d.name for d in profiles_dir.iterdir() if d.is_dir())


class IdentityFiles:
    """Reads/writes SOUL.md, MEMORY.md, USER.md for exactly one profile,
    and assembles them (plus the core instructions and skill listing)
    into a system prompt. Holds no state beyond its own ProfilePaths."""

    def __init__(self, paths: ProfilePaths, memory_char_limit: int = 100000, user_char_limit: int = 100000) -> None:
        self.paths = paths
        self.memory_char_limit = memory_char_limit
        self.user_char_limit = user_char_limit
        self.memory_guard: Optional[Any] = None

    def read_soul(self) -> str:
        return _safe_read(self.paths.soul_md)

    def read_memory(self) -> str:
        return _safe_read(self.paths.memory_md)

    def read_user(self) -> str:
        return _safe_read(self.paths.user_md)

    def append_memory_facts(self, facts: list[str]) -> None:
        """Reflection-only. SOUL.md is deliberately not touched here or
        anywhere else Hermclaw writes automatically. Deduplicates facts."""
        facts = [f.strip() for f in facts if f.strip()]
        if not facts:
            return
        if self.memory_guard is not None:
            from hermclaw.sentinel.memory_guard import MemoryWriteDenied

            filtered = []
            for fact in facts:
                ok, _dna, clean, reason = self.memory_guard.authorize_write(
                    store_name="memory_md", content=fact, category="general"
                )
                if not ok:
                    raise MemoryWriteDenied(reason)
                if clean:
                    filtered.append(clean)
            facts = filtered

        prev_text = self.read_memory()
        current = prev_text.rstrip()

        # Deduplicate existing and incoming facts
        combined = _dedup_lines(current, facts)
        if not combined:
            return

        if len(combined) > self.memory_char_limit:
            logger.warning(
                "profiles.memory_over_limit", profile=self.paths.profile,
                length=len(combined), limit=self.memory_char_limit,
            )
            combined = _trim_to_limit(combined, self.memory_char_limit)
        self.paths.memory_md.write_text(combined, encoding="utf-8")
        if self.memory_guard is not None:
            from hermclaw.sentinel.models import TrustLevel

            dna = self.memory_guard.trust_dna.mint(
                source_type="memory_entry",
                origin="reflection",
                trust_classification=TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
                content=combined,
            )
            self.memory_guard.record_version(
                record_id="memory_md",
                store_name="memory_md",
                profile=self.paths.profile,
                previous_content=prev_text,
                new_content=combined,
                dna=dna,
            )

    def append_user_facts(self, facts: list[str]) -> None:
        """Appends user facts while guarding Tier-A preferences with MemoryGuard."""
        facts = [f.strip() for f in facts if f.strip()]
        if not facts:
            return
        dna = None
        if self.memory_guard is not None:
            from hermclaw.sentinel.memory_guard import MemoryWriteDenied

            filtered = []
            for fact in facts:
                ok, dna, clean, reason = self.memory_guard.authorize_write(
                    store_name="user_md", content=fact, category="user_preference"
                )
                if not ok:
                    raise MemoryWriteDenied(reason)
                if clean:
                    filtered.append(clean)
            facts = filtered

        prev_text = self.read_user()
        current = prev_text.rstrip()

        # Deduplicate existing and incoming facts
        combined = _dedup_lines(current, facts)
        if not combined:
            return

        if len(combined) > self.user_char_limit:
            logger.warning(
                "profiles.user_over_limit", profile=self.paths.profile,
                length=len(combined), limit=self.user_char_limit,
            )
            combined = _trim_to_limit(combined, self.user_char_limit)
        self.paths.user_md.write_text(combined, encoding="utf-8")
        if self.memory_guard is not None and dna is not None:
            self.memory_guard.record_version(
                record_id="user_md",
                store_name="user_md",
                profile=self.paths.profile,
                previous_content=prev_text,
                new_content=combined,
                dna=dna,
            )

    def assemble_system_prompt(
        self,
        recent_summary: Optional[str] = None,
        skills_compact: Optional[list[dict[str, str]]] = None,
    ) -> str:
        parts = [get_core_system_instructions()]

        soul = self.read_soul().strip()
        if soul:
            parts.append("# Identity (SOUL.md)\n\n" + soul)

        memory = self.read_memory().strip()
        if memory:
            parts.append("# Durable Memory (MEMORY.md)\n\n" + memory)

        user = self.read_user().strip()
        if user:
            parts.append("# About the User (USER.md)\n\n" + user)

        if recent_summary and recent_summary.strip():
            parts.append("# Recent Session Summary\n\n" + recent_summary.strip())

        if skills_compact:
            skills_block = "\n".join(f"- **{s['name']}**: {s['description']}" for s in skills_compact)
            parts.append("# Available Skills\n\nAsk to see a skill's full instructions before using it.\n\n" + skills_block)

        return "\n\n".join(parts)
