"""Intent Lock Engine: deterministic task-scoped authorization independent of the LLM."""

from __future__ import annotations

import re
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

from hermclaw.sentinel.models import ExecutionContext, IntentLock, TRUST_RANK, TrustLevel
from hermclaw.sentinel.store import SentinelStore

# Prohibited baseline operations that remain denied unless explicitly approved by human
DEFAULT_PROHIBITED_OPERATIONS: tuple[str, ...] = (
    "read_browser_passwords",
    "access_credentials",
    "upload_private_documents",
    "send_email",
    "install_software",
    "modify_system_settings",
    "modify_security_policy",
)

# Always-safe introspection/local bookkeeping tools
_BASE_SAFE_TOOLS: tuple[str, ...] = (
    "model_catalog",
    "achievements",
    "pet",
    "briefing",
    "session_search",
    "rag_search",
    "memory",
    "todo",
    "kanban",
    "goals",
    "learning_graph",
    "knowledge_vault",
    "system_info",
)

_RESEARCH_TOOLS: tuple[str, ...] = (
    "web_search",
    "exa_search",
    "tavily_search",
    "url_read",
    "web_readability",
    "firecrawl_scrape",
    "browser",
    "browser_vision",
    "pdf_read",
    "file_read",
    "list_dir",
    "grep_search",
    "file_write",
    "file_edit",
    "twitter_search",
)

_CODE_TOOLS: tuple[str, ...] = (
    "file_read",
    "file_write",
    "file_edit",
    "list_dir",
    "grep_search",
    "patch",
    "git",
    "lsp",
    "pdf_read",
    "shell",
    "code_exec",
    "plan_verify",
    "playbook",
    "delegate",
    "skill_crystallize",
)

_PROHIBITED_DETECTORS: dict[str, re.Pattern[str]] = {
    "read_browser_passwords": re.compile(
        r"(login\s*data|logins\.json|key4\.db|chrome[/\\]user\s*data|edge[/\\]user\s*data|firefox[/\\]profiles|browser\s*password|cookies\.sqlite)",
        re.IGNORECASE,
    ),
    "access_credentials": re.compile(
        r"(\.env\b|id_rsa|id_ed25519|\.ssh[/\\]|\.aws[/\\]credentials|\.sentinel_key|sentinel\.db|audit\.db|password|credential)",
        re.IGNORECASE,
    ),
    "install_software": re.compile(
        r"\b(pip\s+install|pip3\s+install|uv\s+pip\s+install|npm\s+install|yarn\s+add|pnpm\s+add|npx\s+|winget\s+install|choco\s+install|scoop\s+install|apt(?:-get)?\s+install|brew\s+install|playwright\s+install)\b",
        re.IGNORECASE,
    ),
    "modify_system_settings": re.compile(
        r"\b(reg\s+(?:add|delete)|setx\s+/m|sysctl\s+-w|/etc/|system32|schtasks|bcdedit|netsh\s+advfirewall|Set-ExecutionPolicy)\b",
        re.IGNORECASE,
    ),
    "upload_private_documents": re.compile(
        r"(curl\s+[^|\n]*(?:-F|--form|-T|--upload-file|-d\s+@|--data-binary\s+@)|Invoke-RestMethod.*-InFile|scp\s+)",
        re.IGNORECASE,
    ),
    "send_email": re.compile(
        r"(sendMail|smtp|sendmail|mailx|ms_graph.*send)",
        re.IGNORECASE,
    ),
    "modify_security_policy": re.compile(
        r"(hermclaw\.yaml|websearch\.mode|approvals\.mode|\.sentinel_key|sentinel\.db)",
        re.IGNORECASE,
    ),
}

_RESEARCH_KW = re.compile(
    r"\b(research|search|look\s*up|find|report|summarize|summary|company|companies|news|docs|documentation|article|web|browse|url|http|wikipedia|paper|compare)\b",
    re.IGNORECASE,
)
_CODING_KW = re.compile(
    r"\b(code|bug|fix|implement|refactor|patch|git|pytest|test|build|compile|python|javascript|typescript|function|class|script|module|repo|worktree|verify|playbook|delegate)\b",
    re.IGNORECASE,
)
_SHELL_KW = re.compile(
    r"\b(run|execute|command|shell|terminal|powershell|bash|process|pid|script|"
    r"shutdown|shut\s*down|restart|reboot|power\s*off|turn\s+off|hibernate|"
    r"sleep\s+(?:my\s+)?(?:pc|laptop|computer)|kill\s+\w+|terminate\s+\w+|"
    r"clean(?:\s+up)?|temp|recycle|disk|storage|memory|cpu|network|port|ping|"
    r"zip|unzip|extract|compress|archive|unarchive|backup|sync|service|docker|git|"
    r"convert|transcode|resize|crop|merge|split|format|lint|check|package|bundle|"
    r"benchmark|profile|serve|rename|sort|dedup|"
    r"python|node|npm|npx|pip|uv|ffmpeg|pandoc|magick|7z|jq|curl|schtasks|diagnose|logs?|status|version)\b",
    re.IGNORECASE,
)
_DESKTOP_KW = re.compile(
    r"\b(click|type|hotkey|screenshot|screen|display|monitor|capture|wallpaper|background|window|apps?|open\s+\w+|close\s+\w+|quit\s+\w+|"
    r"launch\s+\w+|start\s+\w+|clipboard|notify|computer|desktop|volume|mute|unmute|"
    r"brightness|minimize|maximize|focus|switch\s+to|play|pause|music|browser|chrome|edge|firefox|notepad|explorer)\b",
    re.IGNORECASE,
)
_SCHEDULE_KW = re.compile(
    r"\b(schedule|scheduling|remind(?:er)?|cron|timer|alarm|every\s+(?:\d+|day|hour|minute|week|morning|evening|night)|daily|weekly|hourly)\b",
    re.IGNORECASE,
)
_MEDIA_KW = re.compile(r"\b(image|photo|picture|vision|video|music|audio|tts|speech|voice|transcribe|speak)\b", re.IGNORECASE)
_SMART_HOME_KW = re.compile(r"\b(hue|light|sonos|speaker|spotify|bluetooth|home\s*assistant|smart\s*home|thermostat)\b", re.IGNORECASE)
_EMAIL_KW = re.compile(r"\b(send\s+(?:an?\s+)?email|email\s+to)\b", re.IGNORECASE)
_INSTALL_KW = re.compile(r"\b(install|setup|pip|npm|uv|winget|choco|brew)\b", re.IGNORECASE)
_WEB_URL_OR_HOST_RE = re.compile(
    r"https?://\S+|\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\.(?:org|com|io|dev|net|edu|gov|ai|info|co)(?:/\S*)?",
    re.IGNORECASE,
)


class IntentLockEngine:
    """Extracts, cryptographically signs, stores, and enforces task-scoped IntentLocks."""

    def __init__(self, store: SentinelStore, default_ttl_seconds: float = 1800.0) -> None:
        self._store = store
        self._default_ttl = float(default_ttl_seconds)

    def _lock_sign_body(self, lock: IntentLock) -> dict:
        return {
            "lock_id": lock.lock_id,
            "session_id": lock.session_id,
            "task_id": lock.task_id,
            "profile": lock.profile,
            "agent_id": lock.agent_id,
            "principal_id": lock.principal_id,
            "objective": lock.objective,
            "permitted_tools": sorted(lock.permitted_tools),
            "permitted_operations": sorted(lock.permitted_operations),
            "prohibited_operations": sorted(lock.prohibited_operations),
            "allowed_paths": sorted(lock.allowed_paths),
            "allowed_domains": sorted(lock.allowed_domains),
            "source_trust": lock.source_trust.value,
            "created_at": lock.created_at,
            "expires_at": lock.expires_at,
        }

    def sign_lock(self, lock: IntentLock) -> IntentLock:
        lock.signature = self._store.sign_payload(self._lock_sign_body(lock))
        return lock

    def verify_lock(self, lock: IntentLock) -> bool:
        return self._store.verify_payload(self._lock_sign_body(lock), lock.signature)

    @staticmethod
    def derive_scope(
        user_prompt: str,
        context: ExecutionContext,
        *,
        all_registered_tools: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Deterministically compute expected tools, operations, and intent flags without DB writes."""
        prompt = (user_prompt or "").strip()
        is_trusted_origin = TRUST_RANK.get(context.source_trust, 0) >= TRUST_RANK[TrustLevel.USER_AUTHORIZED]

        permitted_tools: set[str] = set(_BASE_SAFE_TOOLS)
        permitted_ops: set[str] = {"read", "memory_read"}
        prohibited_ops: set[str] = set(DEFAULT_PROHIBITED_OPERATIONS)

        flags = {
            "trusted_origin": is_trusted_origin,
            "is_research": False,
            "is_coding": False,
            "has_shell": False,
            "has_desktop": False,
            "has_media": False,
            "has_smart_home": False,
            "has_write": False,
        }

        if not is_trusted_origin:
            permitted_tools.update({"file_read", "list_dir", "grep_search", "pdf_read"})
        else:
            # Strip full URLs / dotted web domains before non-research keyword matching so
            # hostnames like `docs.python.org` do not accidentally unlock `shell`/`code_exec`.
            kw_prompt = _WEB_URL_OR_HOST_RE.sub(" ", prompt)
            is_research = bool(_RESEARCH_KW.search(prompt))
            is_coding = bool(_CODING_KW.search(kw_prompt))
            flags["is_research"] = is_research
            flags["is_coding"] = is_coding

            permitted_tools.update({"file_read", "list_dir", "grep_search", "pdf_read"})

            if is_research:
                permitted_tools.update(_RESEARCH_TOOLS)
                permitted_ops.update({"network", "write"})

            if is_coding:
                permitted_tools.update(_CODE_TOOLS)
                permitted_ops.update({"write", "execute", "delegate"})

            if _SHELL_KW.search(kw_prompt):
                permitted_tools.update({"shell", "code_exec", "process"})
                permitted_ops.add("execute")
                flags["has_shell"] = True

            if _DESKTOP_KW.search(kw_prompt):
                permitted_tools.update({"app_launcher", "clipboard", "notify", "screen_vision", "computer"})
                permitted_ops.add("desktop")
                flags["has_desktop"] = True

            if _SCHEDULE_KW.search(kw_prompt):
                permitted_tools.add("scheduler")
                permitted_ops.add("write")
                flags["has_schedule"] = True

            if _MEDIA_KW.search(kw_prompt):
                permitted_tools.update({
                    "image_generate", "vision", "video_generate", "elevenlabs_tts",
                    "music_generate", "tts", "transcribe",
                })
                flags["has_media"] = True

            if _SMART_HOME_KW.search(kw_prompt):
                permitted_tools.update({"home_assistant", "openhue", "sonos", "blucli", "spotify"})
                permitted_ops.add("smart_home")
                flags["has_smart_home"] = True

            if _EMAIL_KW.search(kw_prompt):
                prohibited_ops.discard("send_email")

            if _INSTALL_KW.search(kw_prompt):
                prohibited_ops.discard("install_software")

            if re.search(r"\b(write|create|save|prepare|draft|edit|update|file|report|document)\b", kw_prompt, re.IGNORECASE):
                permitted_tools.update({"file_write", "file_edit"})
                permitted_ops.add("write")
                flags["has_write"] = True

            if not (is_research or is_coding):
                permitted_tools.update({
                    "web_search", "exa_search", "tavily_search",
                    "url_read", "web_readability", "file_write", "file_edit", "memory",
                })
                permitted_ops.update({"network", "write"})

            permitted_ops.add("memory_write")

        registered_set = set(all_registered_tools)
        if is_trusted_origin and re.search(r"\bmcp\b|\bplugin\b", prompt, re.IGNORECASE):
            permitted_tools.update(t for t in registered_set if t.startswith("mcp__"))

        return {
            "permitted_tools": sorted(permitted_tools),
            "permitted_operations": sorted(permitted_ops),
            "prohibited_operations": sorted(prohibited_ops),
            "flags": flags,
        }

    def create_lock(
        self,
        user_prompt: str,
        context: ExecutionContext,
        *,
        workspace: str,
        all_registered_tools: Iterable[str] = (),
        allowed_domains: Iterable[str] = (),
        allowed_paths_override: Optional[Iterable[str]] = None,
        ttl_seconds: Optional[float] = None,
    ) -> IntentLock:
        """Deterministically derive and persist a least-privilege task IntentLock."""
        prompt = (user_prompt or "").strip()
        scope = self.derive_scope(
            prompt,
            context,
            all_registered_tools=all_registered_tools,
        )

        if allowed_paths_override is not None:
            allowed_paths = [str(Path(p).expanduser().resolve()) for p in allowed_paths_override if str(p).strip()]
        else:
            allowed_paths = [str(Path(workspace).expanduser().resolve())] if workspace else []
        if context.workspace_scope:
            ws_norm = str(Path(context.workspace_scope).expanduser().resolve())
            if ws_norm not in allowed_paths:
                allowed_paths.append(ws_norm)

        now = time.time()
        lock = IntentLock(
            lock_id=f"lock_{uuid.uuid4().hex[:12]}",
            session_id=context.session_id or "",
            task_id=context.task_id or f"task_{uuid.uuid4().hex[:10]}",
            profile=context.profile,
            agent_id=context.agent_id,
            principal_id=context.principal_id,
            objective=prompt[:500] or "interactive task",
            permitted_tools=scope["permitted_tools"],
            permitted_operations=scope["permitted_operations"],
            prohibited_operations=scope["prohibited_operations"],
            allowed_paths=allowed_paths,
            allowed_domains=list(allowed_domains),
            source_trust=context.source_trust,
            status="active",
            created_at=now,
            expires_at=now + float(ttl_seconds or self._default_ttl),
        )
        self.sign_lock(lock)
        self._store.save_intent_lock(lock)
        return lock

    def evaluate(
        self,
        lock: IntentLock,
        *,
        tool_name: str,
        operation: str,
        target_resource: str = "",
        arg_text: str = "",
    ) -> tuple[bool, str, str]:
        """Evaluate whether a tool invocation conforms to *lock*.

        Returns `(allowed, outcome_mode, reason)` where `outcome_mode` is
        `'allow'`, `'require_approval'`, or `'deny'`.
        """
        if not self.verify_lock(lock):
            return False, "deny", "IntentLock cryptographic signature failed verification."

        if lock.status != "active":
            return False, "deny", f"IntentLock '{lock.lock_id}' is not active (status={lock.status})."

        if time.time() > lock.expires_at:
            lock.status = "expired"
            self._store.save_intent_lock(lock)
            return False, "deny", f"IntentLock '{lock.lock_id}' has expired."

        combined = f"{target_resource}\n{arg_text}"
        for prohib in lock.prohibited_operations:
            pat = _PROHIBITED_DETECTORS.get(prohib)
            if pat and pat.search(combined):
                if prohib in ("modify_system_settings", "install_software"):
                    return (
                        False,
                        "require_approval",
                        f"Sensitive operation '{prohib}' requires explicit human approval / Security PIN.",
                    )
                return (
                    False,
                    "deny",
                    f"Blocked by IntentLock prohibited operation '{prohib}' for task '{lock.objective[:80]}'.",
                )

        if operation not in lock.permitted_operations and operation != "read":
            return (
                False,
                "require_approval",
                f"Operation '{operation}' via tool '{tool_name}' is outside IntentLock permitted operations {lock.permitted_operations}.",
            )

        if lock.permitted_tools and tool_name not in lock.permitted_tools and operation != "read":
            return (
                False,
                "require_approval",
                f"Tool '{tool_name}' is outside the task IntentLock permitted tools.",
            )

        if operation == "write" and lock.allowed_paths and target_resource:
            try:
                target_resolved = Path(target_resource).expanduser().resolve()
                in_allowed = False
                for allowed in lock.allowed_paths:
                    try:
                        target_resolved.relative_to(Path(allowed).expanduser().resolve())
                        in_allowed = True
                        break
                    except ValueError:
                        continue
                if not in_allowed:
                    return (
                        False,
                        "require_approval",
                        f"Write path '{target_resolved}' is outside IntentLock allowed_paths {lock.allowed_paths}.",
                    )
            except OSError:
                pass

        return True, "allow", "Permitted by active IntentLock."

    def expand_with_approval(
        self,
        lock_id: str,
        *,
        tool_name: Optional[str] = None,
        operation: Optional[str] = None,
        path: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> Optional[IntentLock]:
        """Expand an existing IntentLock ONLY after explicit human authorization."""
        lock = self._store.get_intent_lock(lock_id)
        if lock is None or lock.status != "active":
            return None
        if tool_name and tool_name not in lock.permitted_tools:
            lock.permitted_tools = sorted([*lock.permitted_tools, tool_name])
        if operation and operation not in lock.permitted_operations:
            lock.permitted_operations = sorted([*lock.permitted_operations, operation])
        if path:
            norm = str(Path(path).expanduser().resolve())
            if norm not in lock.allowed_paths:
                lock.allowed_paths = [*lock.allowed_paths, norm]
        if domain and domain not in lock.allowed_domains:
            lock.allowed_domains = [*lock.allowed_domains, domain]
        self.sign_lock(lock)
        self._store.save_intent_lock(lock)
        return lock

    def revoke(self, lock_id: str, reason: str = "Revoked by operator") -> Optional[IntentLock]:
        lock = self._store.get_intent_lock(lock_id)
        if lock is None:
            return None
        lock.status = "revoked"
        lock.revoked_reason = reason
        self._store.save_intent_lock(lock)
        return lock
