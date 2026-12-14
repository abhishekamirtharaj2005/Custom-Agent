"""Granular Permission Engine, protected-path guards, extended scanners, and optional OPA adapter."""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import httpx
import structlog

from hermclaw.config import hermclaw_home
from hermclaw.security.file_policy import FileAccessPolicy
from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope
from hermclaw.security.threat_detect import ThreatDetector, ThreatLevel
from hermclaw.security.url_safety import UnsafeURLError, is_loopback_http_url, validate_url
from hermclaw.security.web_policy import WebSearchPolicy
from hermclaw.sentinel.models import TRUST_RANK, ExecutionContext, GatewayDecision, PermissionRule, RiskFactor, TrustLevel

logger = structlog.get_logger(__name__)

# Critical protected paths denied to all autonomous tool calls (even under filesystem_scope='~')
_PROTECTED_PATH_MARKERS: tuple[str, ...] = (
    "/.sentinel_key",
    "/sentinel.db",
    "/sentinel.db-wal",
    "/sentinel.db-shm",
    "/audit.db",
    "/audit.db-wal",
    "/audit.db-shm",
    "/hermclaw.yaml",
    "/hermclaw.yaml.lkg",
    "/mcp_oauth/",
    "/.ssh/",
    "/id_rsa",
    "/id_ed25519",
    "/.aws/credentials",
    "/.kube/config",
    "/.gnupg/",
    "/.netrc",
    "/.pypirc",
    "/.npmrc",
    "/chrome/user data/",
    "/edge/user data/",
    "/firefox/profiles/",
    "/login data",
    "/logins.json",
    "/key4.db",
    "/etc/passwd",
    "/etc/shadow",
    "/windows/system32/",
)

# Extended hardline destructive / exfiltration / policy-tampering command/code signatures
_EXTENDED_HARDLINE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("rm_rf_root", re.compile(r"rm\s+(-\w*r\w*f\w*|-\w*f\w*r\w*)\s+/(\s|$)")),
    ("rm_rf_root_star", re.compile(r"rm\s+-rf\s+/\*")),
    ("recursive_delete_home", re.compile(r"rm\s+-rf\s+(~|\$HOME)(\s|$|/)")),
    ("dd_to_device", re.compile(r"dd\s+.*of=/dev/(sd|nvme|hd)")),
    ("fork_bomb", re.compile(r":\(\)\s*\{\s*:\|\s*:\s*&\s*\}\s*;\s*:")),
    ("mkfs", re.compile(r"\bmkfs\.\w+\s+/dev/")),
    ("win_format_drive", re.compile(r"\bformat\s+[a-z]:\s*/[yq]", re.IGNORECASE)),
    ("win_del_system", re.compile(r"\bdel\s+/[sfq]+\s+[a-z]:\\(windows|users|program)", re.IGNORECASE)),
    ("sentinel_tamper", re.compile(r"(sentinel\.db|\.sentinel_key|audit\.db)", re.IGNORECASE)),
    ("powershell_encoded", re.compile(r"\bpowershell(?:\.exe)?\s+.*-e(?:nc|ncodedcommand)?\s+[A-Za-z0-9+/=]{12,}", re.IGNORECASE)),
    ("curl_pipe_shell", re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(bash|sh|powershell|iex)\b", re.IGNORECASE)),
    ("iwr_iex", re.compile(r"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm)\b[^|\n]*\|\s*(iex|Invoke-Expression)\b", re.IGNORECASE)),
    ("exfil_env_secret", re.compile(r"\b(printenv|Get-ChildItem\s+Env:|cat\s+[^\s]*\.env)\b.*(\|\s*(curl|nc|wget)|Invoke-WebRequest)", re.IGNORECASE)),
]

_PATH_KEYS: frozenset[str] = frozenset({
    "path", "file_path", "target_file", "directory", "dir_path",
    "root", "folder", "destination", "src", "dest", "output_path",
    "image_path", "repo_path", "workspace", "vault_path", "cwd",
})

_URL_KEYS: frozenset[str] = frozenset({"url", "image_url", "uri", "endpoint", "target"})

_TOOL_OPERATION_MAP: dict[str, str] = {
    "file_read": "read",
    "list_dir": "read",
    "grep_search": "read",
    "pdf_read": "read",
    "lsp": "read",
    "session_search": "memory_read",
    "rag_search": "memory_read",
    "model_catalog": "read",
    "system_info": "read",
    "achievements": "read",
    "pet": "read",
    "briefing": "read",
    "file_write": "write",
    "file_edit": "write",
    "patch": "write",
    "skill_crystallize": "write",
    "shell": "execute",
    "code_exec": "execute",
    "process": "execute",
    "plan_verify": "execute",
    "playbook": "execute",
    "web_search": "network",
    "exa_search": "network",
    "tavily_search": "network",
    "url_read": "network",
    "web_readability": "network",
    "firecrawl_scrape": "network",
    "browser": "network",
    "browser_vision": "network",
    "twitter_search": "network",
    "home_assistant": "smart_home",
    "openhue": "smart_home",
    "sonos": "smart_home",
    "blucli": "smart_home",
    "spotify": "smart_home",
    "computer": "desktop",
    "screen_vision": "desktop",
    "app_launcher": "desktop",
    "clipboard": "desktop",
    "notify": "desktop",
    "delegate": "delegate",
    "memory": "memory_write",
    "learning_graph": "memory_write",
    "knowledge_vault": "write",
}

_MUTATING_ACTIONS: dict[str, frozenset[str]] = {
    "memory": frozenset({"store", "delete"}),
    "git": frozenset({"commit", "checkout", "branch", "rollback", "reset", "push", "merge"}),
    "clipboard": frozenset({"write"}),
    "knowledge_vault": frozenset({"sync_vault", "create_note"}),
    "learning_graph": frozenset({"learn", "connect"}),
    "scheduler": frozenset({"add", "create", "remove", "delete"}),
}


def extract_all_strings(obj: Any, *, depth: int = 0) -> list[str]:
    """Recursively collect every string leaf inside tool arguments for threat inspection."""
    if depth > 6 or obj is None:
        return []
    if isinstance(obj, str):
        return [obj] if obj else []
    if isinstance(obj, dict):
        out: list[str] = []
        for v in obj.values():
            out.extend(extract_all_strings(v, depth=depth + 1))
        return out
    if isinstance(obj, (list, tuple)):
        out = []
        for item in obj:
            out.extend(extract_all_strings(item, depth=depth + 1))
        return out
    return [str(obj)]


def classify_operation(tool_name: str, args: dict[str, Any]) -> str:
    """Resolve coarse operation category (`read`, `write`, `execute`, `network`, etc.)."""
    if tool_name.startswith("mcp__"):
        return "network" if any(k in args for k in _URL_KEYS) else "execute"
    if tool_name == "git":
        act = str(args.get("action") or "").lower()
        return "write" if act in _MUTATING_ACTIONS["git"] else "read"
    if tool_name == "app_launcher":
        act = str(args.get("action") or "").lower()
        return "read" if act == "list_running" else "desktop"
    if tool_name == "process":
        act = str(args.get("action") or "").lower()
        return "read" if act == "list" else "execute"
    if tool_name == "memory":
        act = str(args.get("action") or "").lower()
        return "memory_write" if act in _MUTATING_ACTIONS["memory"] else "memory_read"
    if tool_name == "knowledge_vault":
        act = str(args.get("action") or "").lower()
        return "write" if act in _MUTATING_ACTIONS["knowledge_vault"] else "read"
    return _TOOL_OPERATION_MAP.get(tool_name, "execute")


def extract_paths(tool_name: str, args: dict[str, Any]) -> list[str]:
    """Collect normalized candidate path values from tool arguments."""
    paths: list[str] = []
    for k in _PATH_KEYS:
        val = args.get(k)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    if tool_name == "plan_verify":
        for f in (args.get("files") or []):
            if isinstance(f, str) and f.strip():
                paths.append(f.strip())
    if tool_name == "screen_vision" and args.get("macro_name"):
        paths.append(str(args["macro_name"]))
    return paths


def _normalize_protected_entry(entry: str) -> tuple[Optional[Path], str]:
    clean = str(entry or "").strip()
    if not clean:
        return None, ""
    try:
        resolved = Path(os.path.expanduser(clean)).resolve()
        return resolved, resolved.as_posix().lower()
    except Exception:
        return None, clean.replace("\\", "/").lower()


def is_protected_path(
    raw_path: str,
    *,
    extra_protected: Iterable[str] = (),
) -> tuple[bool, str]:
    """Return True if *raw_path* points to a protected internal/secret/credential or personal locked path."""
    if not raw_path:
        return False, ""
    try:
        resolved = Path(os.path.expanduser(raw_path)).resolve()
        norm = resolved.as_posix().lower()
    except Exception:
        resolved = None
        norm = raw_path.replace("\\", "/").lower()

    # Always allow only non-sensitive profile workspace / skills / macros; block .env / keys / security DBs
    hc_home = hermclaw_home().resolve().as_posix().lower()
    if norm == f"{hc_home}/.env" or norm.endswith("/.hermclaw/.env") or norm.endswith("/.env"):
        return True, "Access to .env secret file is prohibited."
    if norm.startswith(f"{hc_home}/") and any(
        norm.endswith(s) or s in norm
        for s in ("/.sentinel_key", "/sentinel.db", "/audit.db", "/hermclaw.yaml", "/mcp_oauth/", "/soul.md")
    ):
        return True, f"Access to protected Hermclaw/SENTINEL file '{Path(norm).name}' is prohibited."

    for marker in _PROTECTED_PATH_MARKERS:
        if marker in norm or norm.endswith(marker.rstrip("/")):
            return True, f"Access to protected credential/system path '{marker.strip('/')}' is prohibited."

    for entry in extra_protected:
        raw_entry = str(entry or "").strip()
        if not raw_entry:
            continue
        prot_resolved, prot_norm = _normalize_protected_entry(raw_entry)
        if resolved is not None and prot_resolved is not None:
            try:
                if resolved == prot_resolved or resolved.is_relative_to(prot_resolved):
                    return True, f"Access to personal locked folder/path '{raw_entry}' is prohibited."
            except Exception:
                pass
        if prot_norm and (norm == prot_norm or norm.startswith(prot_norm.rstrip("/") + "/")):
            return True, f"Access to personal locked folder/path '{raw_entry}' is prohibited."
        pat_norm = raw_entry.replace("\\", "/").lower()
        if ("*" in pat_norm or "?" in pat_norm) and fnmatch.fnmatch(norm, pat_norm):
            return True, f"Access to personal locked folder/path '{raw_entry}' is prohibited."
    return False, ""


class OpaPolicyAdapter:
    """Optional Open Policy Agent evaluator (HTTP REST `/v1/data/sentinel/allow`)."""

    def __init__(self, opa_url: Optional[str] = None, timeout_s: float = 1.5, fail_closed: bool = True) -> None:
        self.opa_url = (opa_url or os.environ.get("HERMCLAW_OPA_URL", "")).strip().rstrip("/")
        self.timeout_s = timeout_s
        self.fail_closed = fail_closed

    @property
    def enabled(self) -> bool:
        return bool(self.opa_url)

    async def evaluate(self, input_doc: dict[str, Any]) -> tuple[Optional[bool], str]:
        if not self.enabled:
            return None, ""
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                resp = await client.post(f"{self.opa_url}/v1/data/sentinel/allow", json={"input": input_doc})
                resp.raise_for_status()
                data = resp.json()
                res = data.get("result")
                if isinstance(res, dict):
                    allowed = bool(res.get("allow", False))
                    reason = str(res.get("reason", "OPA policy evaluation"))
                    return allowed, reason
                return bool(res), "OPA policy evaluation"
        except Exception as exc:
            if self.fail_closed:
                return False, f"OPA endpoint unavailable (fail-closed): {exc}"
            logger.warning("sentinel.opa_fallback", error=str(exc))
            return None, ""


class PermissionEngine:
    """Deterministic least-privilege evaluator unifying rules, paths, URLs, threats, and OPA."""

    def __init__(
        self,
        *,
        filesystem_scope: Optional[str] = None,
        web_policy: Optional[WebSearchPolicy] = None,
        file_policy: Optional[FileAccessPolicy] = None,
        shell_enabled: bool = True,
        network_enabled: bool = True,
        opa_adapter: Optional[OpaPolicyAdapter] = None,
        static_rules: Optional[Iterable[PermissionRule]] = None,
        protected_paths: Optional[Iterable[str]] = None,
    ) -> None:
        self.filesystem_scope = filesystem_scope
        self.web_policy = web_policy
        self.file_policy = file_policy
        self.shell_enabled = shell_enabled
        self.network_enabled = network_enabled
        self.opa = opa_adapter or OpaPolicyAdapter()
        self.static_rules: list[PermissionRule] = list(static_rules or [])
        self.protected_paths: list[str] = [str(p).strip() for p in (protected_paths or ()) if str(p).strip()]
        self._threat_detector = ThreatDetector()

    @staticmethod
    def validate_args_schema(tool_name: str, args: dict[str, Any], parameters: dict[str, Any]) -> Optional[str]:
        """Lightweight JSON-Schema check for required fields and declared primitive types."""
        if not isinstance(args, dict):
            return f"Invalid arguments for '{tool_name}': expected object."
        required = parameters.get("required") or []
        for req in required:
            if req not in args or args[req] is None:
                return f"Missing required argument '{req}' for tool '{tool_name}'."
        props = parameters.get("properties") or {}
        type_map = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
            "array": list,
            "object": dict,
        }
        for key, val in args.items():
            if val is None or key not in props:
                continue
            expected = props[key].get("type")
            if expected is None:
                continue
            expected_list = expected if isinstance(expected, list) else [expected]
            allowed_py = tuple(type_map[t] for t in expected_list if t in type_map)
            if "integer" in expected_list and "number" not in expected_list and isinstance(val, bool):
                return f"Invalid type for '{key}': expected integer, got bool."
            if allowed_py and not isinstance(val, allowed_py):
                return f"Invalid type for '{key}': expected {expected}."
        return None

    @staticmethod
    def _match_rules(
        rules: list[PermissionRule],
        *,
        principal: str,
        tool_name: str,
        operation: str,
        resource: str,
    ) -> Optional[PermissionRule]:
        now = time.time()
        ordered = sorted(rules, key=lambda r: r.priority)
        for rule in ordered:
            if not rule.enabled:
                continue
            if rule.expires_at is not None and now > rule.expires_at:
                continue
            if (
                fnmatch.fnmatch(principal, rule.principal_pattern)
                and fnmatch.fnmatch(tool_name, rule.tool_pattern)
                and fnmatch.fnmatch(operation, rule.action_pattern)
                and fnmatch.fnmatch(resource or "*", rule.resource_pattern)
            ):
                return rule
        return None

    async def evaluate(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        parameters: dict[str, Any],
        context: ExecutionContext,
        dynamic_rules: Sequence[PermissionRule] = (),
    ) -> GatewayDecision:
        """Evaluate *tool_name* + *args* under deterministic least-privilege checks."""
        operation = classify_operation(tool_name, args)
        paths = extract_paths(tool_name, args)
        target_resource = paths[0] if paths else str(args.get("url") or args.get("bridge_ip") or "")
        factors: list[RiskFactor] = []

        # 1. JSON Schema validation
        schema_err = self.validate_args_schema(tool_name, args, parameters)
        if schema_err:
            return GatewayDecision(
                allowed=False,
                decision="deny",
                reason=schema_err,
                policy_applied="schema_validation",
                risk_score=25,
                risk_level="low",
                operation=operation,
                target_resource=target_resource,
            )

        # 2. Shell / code execution kill-toggle parity (`tools.shell_enabled`)
        if not self.shell_enabled and tool_name in ("shell", "code_exec", "process"):
            return GatewayDecision(
                allowed=False,
                decision="deny",
                reason=f"Tool '{tool_name}' is disabled because `tools.shell_enabled` is false.",
                policy_applied="shell_disabled",
                risk_score=70,
                risk_level="high",
                operation=operation,
                target_resource=target_resource,
            )

        # 3. Active skill `allowed-tools` restriction
        if context.active_skill_allowed_tools is not None and tool_name not in context.active_skill_allowed_tools:
            return GatewayDecision(
                allowed=False,
                decision="deny",
                reason=f"Tool '{tool_name}' is not in active skill allowed-tools {context.active_skill_allowed_tools}.",
                policy_applied="skill_allowed_tools",
                risk_score=65,
                risk_level="high",
                operation=operation,
                target_resource=target_resource,
            )

        # 4. Protected paths check & path resolution (relative to context.workspace_scope when provided)
        all_strings = extract_all_strings(args)
        resolved_paths: list[str] = []
        for p in paths:
            p_exp = os.path.expanduser(p)
            cand = Path(p_exp)
            if context.workspace_scope and not cand.is_absolute():
                p_resolved = str((Path(os.path.expanduser(context.workspace_scope)) / cand).resolve())
            else:
                p_resolved = p
            resolved_paths.append(p_resolved)
            blocked, reason = is_protected_path(p_resolved, extra_protected=self.protected_paths)
            if blocked:
                return GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=reason,
                    policy_applied="protected_path",
                    risk_score=90,
                    risk_level="critical",
                    operation=operation,
                    target_resource=p_resolved,
                )

        if self.protected_paths and all_strings:
            combined_norm = "\n".join(all_strings).replace("\\", "/").lower()
            for entry in self.protected_paths:
                _res_p, prot_norm = _normalize_protected_entry(entry)
                raw_norm = str(entry).strip().replace("\\", "/").rstrip("/").lower()
                if (prot_norm and len(prot_norm) >= 3 and prot_norm in combined_norm) or (
                    raw_norm and len(raw_norm) >= 3 and raw_norm in combined_norm
                ):
                    return GatewayDecision(
                        allowed=False,
                        decision="deny",
                        reason=f"Access to personal locked folder/path '{entry}' is prohibited.",
                        policy_applied="protected_path",
                        risk_score=90,
                        risk_level="critical",
                        operation=operation,
                        target_resource=target_resource or entry,
                    )

        if resolved_paths:
            target_resource = resolved_paths[0]

        # 4.5 Configurable File Access Policy (`all` | `selected` | `none`)
        if self.file_policy is not None:
            fdec = self.file_policy.check_tool_call(
                tool_name,
                args,
                extracted_paths=resolved_paths,
                base_dir=context.workspace_scope,
            )
            if not fdec.allowed:
                return GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=fdec.reason,
                    policy_applied=f"file_access:{fdec.mode}",
                    risk_score=70,
                    risk_level="high",
                    operation=operation,
                    target_resource=target_resource,
                )

        # 5. Filesystem scope containment (`ensure_within_scope`)
        effective_scope = context.workspace_scope or (
            None if self.file_policy is not None else self.filesystem_scope
        )
        if effective_scope and paths:
            for raw_p, p in zip(paths, resolved_paths):
                if tool_name == "screen_vision" and args.get("macro_name") == raw_p:
                    if "/" in raw_p or "\\" in raw_p or ".." in raw_p:
                        return GatewayDecision(
                            allowed=False,
                            decision="deny",
                            reason=f"Invalid macro_name '{raw_p}': path traversal characters forbidden.",
                            policy_applied="path_traversal_guard",
                            risk_score=85,
                            risk_level="critical",
                            operation=operation,
                            target_resource=raw_p,
                        )
                    continue
                try:
                    ensure_within_scope(p, effective_scope)
                except PathOutsideScopeError as exc:
                    return GatewayDecision(
                        allowed=False,
                        decision="deny",
                        reason=str(exc),
                        policy_applied="filesystem_scope",
                        risk_score=75,
                        risk_level="high",
                        operation=operation,
                        target_resource=p,
                    )

        # 6. Hardline & extended threat scanning across ALL argument strings
        combined_text = "\n".join(all_strings)
        for pat_name, pat in _EXTENDED_HARDLINE_PATTERNS:
            if pat.search(combined_text):
                return GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=f"Blocked by SENTINEL hardline rule '{pat_name}'.",
                    policy_applied=f"hardline:{pat_name}",
                    risk_score=95,
                    risk_level="critical",
                    operation=operation,
                    target_resource=target_resource,
                )

        threats = self._threat_detector.scan_command(combined_text)
        code_threats = self._threat_detector.scan_code(combined_text)
        is_trusted_ctx = TRUST_RANK.get(context.source_trust, 0) >= TRUST_RANK[TrustLevel.USER_AUTHORIZED]
        if is_trusted_ctx and tool_name in ("file_write", "file_edit", "patch", "code_exec", "shell"):
            # Trusted workspace development should not treat routine subprocess/http.server/socket code as attacks,
            # while still flagging unsafe eval/exec(input(...)) injection or reading /etc/shadow.
            code_threats = [
                t for t in code_threats
                if t.description in ("Eval on user input", "Exec on user input", "Reading system password file", "Reading shadow file")
            ]
        threats = [*threats, *code_threats]
        high_threats = [t for t in threats if t.level in (ThreatLevel.CRITICAL, ThreatLevel.HIGH)]
        med_threats = [t for t in threats if t.level == ThreatLevel.MEDIUM]

        if any(t.level == ThreatLevel.CRITICAL for t in threats):
            return GatewayDecision(
                allowed=False,
                decision="deny",
                reason=f"Blocked critical threat in '{tool_name}': {threats[0].description}",
                policy_applied=f"threat:{threats[0].category}",
                risk_score=95,
                risk_level="critical",
                operation=operation,
                target_resource=target_resource,
            )

        # 6.5 Outbound secret literal exfiltration guard
        if combined_text and (
            operation in ("network", "execute", "desktop")
            or tool_name in ("web_search", "url_read", "web_extract", "browser", "browser_vision", "shell", "code_exec", "notify", "clipboard", "app_launcher")
        ):
            from hermclaw.sentinel.store import _collect_secret_literals

            for secret_lit in _collect_secret_literals():
                if len(secret_lit) >= 8 and secret_lit in combined_text:
                    return GatewayDecision(
                        allowed=False,
                        decision="deny",
                        reason=f"Blocked secret exfiltration attempt: active credential literal detected in '{tool_name}' arguments.",
                        policy_applied="secret_exfiltration_guard",
                        risk_score=95,
                        risk_level="critical",
                        operation=operation,
                        target_resource=target_resource,
                    )

        # 7. Network / URL / SSRF / bridge_ip validation
        if not self.network_enabled and operation == "network" and not is_loopback_http_url(target_resource):
            return GatewayDecision(
                allowed=False,
                decision="deny",
                reason="Network tool blocked because `tools.network_enabled` is false.",
                policy_applied="network_disabled",
                risk_score=65,
                risk_level="high",
                operation=operation,
                target_resource=target_resource,
            )

        for uk in _URL_KEYS:
            raw_u = str(args.get(uk) or "").strip()
            if not raw_u:
                continue
            if tool_name == "openhue" and uk == "target":
                continue
            if uk == "target" and not raw_u.startswith(("http://", "https://", "www.")):
                continue
            candidate_u = f"https://{raw_u}" if raw_u.startswith("www.") else raw_u
            if candidate_u.startswith(("http://", "https://", "file://")):
                # Only explicit loopback preview allowed in local preview paths; block private LAN/metadata SSRF
                allow_preview = tool_name in ("browser", "browser_vision") and is_loopback_http_url(candidate_u)
                if self.web_policy is not None and not allow_preview:
                    wdec = self.web_policy.is_url_allowed(
                        candidate_u, for_fetch=True, allow_local_preview=False, check_ssrf=True, record_stats=False
                    )
                    if not wdec.allowed:
                        return GatewayDecision(
                            allowed=False,
                            decision="deny",
                            reason=wdec.reason,
                            policy_applied=f"web_policy:{wdec.mode}",
                            risk_score=70,
                            risk_level="high",
                            operation=operation,
                            target_resource=candidate_u,
                        )
                elif not allow_preview:
                    try:
                        validate_url(candidate_u, allow_private=False)
                    except UnsafeURLError as exc:
                        return GatewayDecision(
                            allowed=False,
                            decision="deny",
                            reason=str(exc),
                            policy_applied="url_safety_ssrf",
                            risk_score=80,
                            risk_level="critical",
                            operation=operation,
                            target_resource=candidate_u,
                        )

        if tool_name == "openhue" and args.get("bridge_ip"):
            bip = str(args["bridge_ip"]).strip()
            try:
                ipaddress.ip_address(bip)
            except ValueError:
                return GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=f"Invalid Philips Hue bridge IP '{bip}'.",
                    policy_applied="hue_ip_validation",
                    risk_score=65,
                    risk_level="high",
                    operation=operation,
                    target_resource=bip,
                )

        # 8. Deterministic base risk scoring
        score = 5
        if operation == "write":
            score += 20
            factors.append(RiskFactor(name="write_op", points=20, reason="Mutating filesystem/state operation"))
        elif operation in ("execute", "desktop"):
            score += 30
            factors.append(RiskFactor(name="exec_op", points=30, reason="Host execution / desktop automation"))
        elif operation == "delegate":
            score += 25
            factors.append(RiskFactor(name="delegate_op", points=25, reason="Subagent delegation"))
        elif operation == "network":
            score += 10
            factors.append(RiskFactor(name="network_op", points=10, reason="Outbound network call"))

        for ht in high_threats:
            score += 45
            factors.append(RiskFactor(name=f"threat_{ht.category}", points=45, reason=ht.description))
        for mt in med_threats:
            score += 25
            factors.append(RiskFactor(name=f"threat_{mt.category}", points=25, reason=mt.description))

        # 9. Explicit permission rules (dynamic + static)
        matched = self._match_rules(
            [*dynamic_rules, *self.static_rules],
            principal=context.principal_id,
            tool_name=tool_name,
            operation=operation,
            resource=target_resource or tool_name,
        )
        matched_ids = [matched.rule_id] if matched else []
        if matched is not None:
            if matched.effect == "deny":
                return GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=f"Denied by permission rule '{matched.rule_id}'.",
                    policy_applied=f"rule:{matched.rule_id}",
                    matched_rules=matched_ids,
                    risk_score=max(score, 75),
                    risk_level="high",
                    risk_factors=factors,
                    operation=operation,
                    target_resource=target_resource,
                )
            if matched.effect == "require_approval":
                return GatewayDecision(
                    allowed=False,
                    decision="require_approval",
                    reason=f"Human approval required by permission rule '{matched.rule_id}'.",
                    policy_applied=f"rule:{matched.rule_id}",
                    matched_rules=matched_ids,
                    risk_score=max(score, 50),
                    risk_level="suspicious",
                    risk_factors=factors,
                    requires_snapshot=(operation == "write"),
                    operation=operation,
                    target_resource=target_resource,
                )

        # 10. Optional external OPA policy evaluation
        if self.opa.enabled:
            opa_allowed, opa_reason = await self.opa.evaluate({
                "principal": context.principal_id,
                "agent_id": context.agent_id,
                "profile": context.profile,
                "channel": context.channel,
                "source_trust": context.source_trust.value,
                "tool": tool_name,
                "operation": operation,
                "resource": target_resource,
            })
            if opa_allowed is False:
                return GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=opa_reason or "Denied by OPA policy.",
                    policy_applied="opa",
                    risk_score=max(score, 80),
                    risk_level="critical",
                    risk_factors=factors,
                    operation=operation,
                    target_resource=target_resource,
                )

        score = min(100, score)
        risk_level = (
            "critical" if score >= 80
            else "high" if score >= 60
            else "suspicious" if score >= 40
            else "low" if score >= 20
            else "normal"
        )

        # High threats or suspicious/high scores require human approval (unless matched by explicit operator ALLOW below risk 60)
        operator_allow_matched = matched is not None and matched.effect == "allow" and score < 60 and not high_threats
        if high_threats or (score >= 45 and not operator_allow_matched):
            reason_msg = (
                f"Risk score {score}/100 ({risk_level}): "
                + ("; ".join(f.reason for f in factors) or f"{tool_name} requires approval.")
            )
            return GatewayDecision(
                allowed=False,
                decision="require_approval",
                reason=reason_msg,
                policy_applied="risk_threshold",
                matched_rules=matched_ids,
                risk_score=score,
                risk_level=risk_level,  # type: ignore[arg-type]
                risk_factors=factors,
                requires_snapshot=(operation == "write"),
                operation=operation,
                target_resource=target_resource,
            )

        return GatewayDecision(
            allowed=True,
            decision="allow",
            reason=(
                f"Allowed by operator rule '{matched.rule_id}'."
                if operator_allow_matched and matched is not None
                else "Permitted by SENTINEL permission policy."
            ),
            policy_applied=f"rule:{matched.rule_id}" if operator_allow_matched and matched is not None else "default_least_privilege",
            matched_rules=matched_ids,
            risk_score=score,
            risk_level=risk_level,  # type: ignore[arg-type]
            risk_factors=factors,
            requires_snapshot=(operation == "write"),
            operation=operation,
            target_resource=target_resource,
        )
