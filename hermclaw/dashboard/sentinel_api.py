"""SENTINEL Dashboard Security Middleware, Signed Preview Tokens & REST/WebSocket API.

Provides:
- Fail-closed operator token authentication (auto-generated into ``hermclaw_home() / ".env"``
  with owner-only permissions when ``HERMCLAW_DASHBOARD_TOKEN`` is unset).
- HttpOnly / SameSite=Strict session cookie exchange (``/api/auth/session``).
- WebSocket Origin (CSWSH) and token validation helpers.
- HMAC-SHA256 signed artifact preview directory tokens and safe path checks.
- Live WebSocket hub + complete ``/api/sentinel/*`` REST endpoints backed by real
  ``SentinelGateway``, ``SentinelStore``, ``EmergencyController``, ``MemoryGuard``,
  ``ReversibleActionEngine``, and ``AgentIsolationManager`` engines.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from hermclaw.config import HermclawConfig, load_config
from hermclaw.security.file_policy import FileAccessPolicy
from hermclaw.sentinel.alerts import AlertSettings
from hermclaw.sentinel.behavior import BehaviorThresholds
from hermclaw.sentinel.budget import BudgetSettings
from hermclaw.sentinel.gateway import SentinelGateway
from hermclaw.sentinel.models import PermissionRule
from hermclaw.sentinel.permissions import is_protected_path
from hermclaw.sentinel.store import SentinelStore


class AuthSessionRequest(BaseModel):
    token: str


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    decided_by: str = "dashboard-operator"
    scope: str = "once"  # once | task | always
    pin: Optional[str] = None
    new_pin: Optional[str] = None


class SecurityPinRequest(BaseModel):
    pin: Optional[str] = None
    current_pin: Optional[str] = None
    require_pin_for_critical: Optional[bool] = None
    require_pin_for_owner: Optional[bool] = None


class ProtectedPathsRequest(BaseModel):
    paths: Optional[list[str]] = None
    add: Optional[str] = None
    remove: Optional[str] = None


class PermissionRuleRequest(BaseModel):
    rule_id: Optional[str] = None
    priority: int = 100
    effect: str = "deny"
    principal_pattern: str = "*"
    tool_pattern: str = "*"
    action_pattern: str = "*"
    resource_pattern: str = "*"
    conditions: dict[str, Any] = {}
    enabled: bool = True


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str = "Triggered via SENTINEL Dashboard"


class ContainRequest(BaseModel):
    reason: str = "Manual containment via SENTINEL Dashboard"
    suspended_tools: list[str] = ["shell", "code_exec", "process", "computer", "app_launcher", "delegate"]
    freeze_memory: bool = True
    lock_network: bool = False


class ResumeRequest(BaseModel):
    reason: str = "Resumed by authorized operator via SENTINEL Dashboard"


class ApprovalModeRequest(BaseModel):
    mode: Optional[str] = None
    enabled: Optional[bool] = None


class MemoryRollbackRequest(BaseModel):
    revision_id: int


class MemoryQuarantineRequest(BaseModel):
    quarantined: bool = True


class StopProcessRequest(BaseModel):
    reason: str = "Stopped by operator via SENTINEL Dashboard"
    stopped_by: str = "dashboard-operator"


class SandboxNetworkRequest(BaseModel):
    isolated: Optional[bool] = None
    network: Optional[str] = None


class BudgetSettingsRequest(BaseModel):
    daily_limit_usd: Optional[float] = None
    monthly_limit_usd: Optional[float] = None
    per_turn_warn_usd: Optional[float] = None
    warn_at_percent: Optional[int] = None
    pause_on_limit: Optional[bool] = None
    spike_multiplier: Optional[float] = None


class ThresholdsRequest(BaseModel):
    low_risk: int
    suspicious: int
    high_risk: int
    critical: int


class AlertSettingsRequest(BaseModel):
    enabled: Optional[bool] = None
    notify_on_block: Optional[bool] = None
    notify_on_emergency: Optional[bool] = None
    notify_on_budget: Optional[bool] = None
    notify_on_approval: Optional[bool] = None
    remote_control_enabled: Optional[bool] = None
    telegram_chat_id: Optional[str] = None
    min_risk_score: Optional[int] = None
    telegram_bot_token: Optional[str] = None
    discord_webhook_url: Optional[str] = None
    slack_webhook_url: Optional[str] = None
    custom_webhook_url: Optional[str] = None
    clear_telegram_bot_token: bool = False
    clear_discord_webhook_url: bool = False
    clear_slack_webhook_url: bool = False
    clear_custom_webhook_url: bool = False


class IncidentResolveRequest(BaseModel):
    resolved_by: str = "dashboard-operator"


class TelegramVerifyRequest(BaseModel):
    telegram_bot_token: Optional[str] = None


class TerminateAgentRequest(BaseModel):
    reason: str = "Terminated via SENTINEL Dashboard"


def _apply_owner_only_perms(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def resolve_dashboard_home(svc: Any = None) -> Path:
    """Resolve current Hermclaw home directory (respects test monkeypatching)."""
    import hermclaw.dashboard.service as dash_service_mod

    return Path(dash_service_mod.hermclaw_home())


def _read_env_var_from_file(env_file: Path, key: str) -> str:
    if not env_file.exists():
        return ""
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, _, v = stripped.partition("=")
            if k.strip() == key:
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    except OSError:
        pass
    return ""


def _append_env_var_to_file(env_file: Path, key: str, value: str) -> None:
    env_file.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_file.exists():
        try:
            lines = env_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
    kept = [
        ln
        for ln in lines
        if not (ln.strip() and not ln.strip().startswith("#") and "=" in ln and ln.partition("=")[0].strip() == key)
    ]
    kept.append(f'{key}="{value}"')
    env_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
    _apply_owner_only_perms(env_file)


def ensure_dashboard_token(home_dir: Optional[Path] = None) -> str:
    """Return active dashboard bearer token, generating & persisting one if unset."""
    env_tok = os.environ.get("HERMCLAW_DASHBOARD_TOKEN", "").strip()
    if env_tok:
        return env_tok

    resolved_home = home_dir or resolve_dashboard_home()
    env_file = resolved_home / ".env"
    file_tok = _read_env_var_from_file(env_file, "HERMCLAW_DASHBOARD_TOKEN")
    if file_tok:
        return file_tok

    generated = secrets.token_urlsafe(32)
    try:
        _append_env_var_to_file(env_file, "HERMCLAW_DASHBOARD_TOKEN", generated)
    except OSError:
        pass
    return generated


def dashboard_auth_headers(home_dir: Optional[Path] = None) -> dict[str, str]:
    """Return Bearer authorization headers for authenticated dashboard API requests."""
    return {"Authorization": f"Bearer {ensure_dashboard_token(home_dir)}"}


def session_cookie_value(token: str) -> str:
    """Derive a domain-separated HttpOnly session cookie value from the operator token."""
    return hmac.new(token.encode("utf-8"), b"hermclaw-dashboard-session-v1", hashlib.sha256).hexdigest()


def is_local_origin(origin: Optional[str]) -> bool:
    """Allow empty/non-browser origins or strict loopback origins; block cross-site hosts."""
    if not origin:
        return True
    parsed = urlparse(origin.strip())
    host = (parsed.hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def verify_token_candidate(candidate: Optional[str], expected_token: str) -> bool:
    if not candidate or not expected_token:
        return False
    return hmac.compare_digest(candidate.strip(), expected_token.strip())


def authorize_http_request(request: Request, expected_token: str) -> bool:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        if verify_token_candidate(auth[7:].strip(), expected_token):
            return True
    cookie_val = request.cookies.get("hermclaw_session") or ""
    expected_cookie = session_cookie_value(expected_token)
    if cookie_val and (
        hmac.compare_digest(cookie_val, expected_cookie)
        or hmac.compare_digest(cookie_val, expected_token)
    ):
        return True
    return False


def authorize_websocket(websocket: WebSocket, expected_token: str) -> tuple[bool, str]:
    origin = websocket.headers.get("origin")
    if origin and not is_local_origin(origin):
        return False, "Rejected cross-site WebSocket Origin."
    auth = websocket.headers.get("authorization") or ""
    if auth.lower().startswith("bearer ") and verify_token_candidate(auth[7:].strip(), expected_token):
        return True, "ok"
    cookie_val = websocket.cookies.get("hermclaw_session") or ""
    expected_cookie = session_cookie_value(expected_token)
    if cookie_val and (
        hmac.compare_digest(cookie_val, expected_cookie)
        or hmac.compare_digest(cookie_val, expected_token)
    ):
        return True, "ok"
    query_tok = websocket.query_params.get("token") or ""
    if query_tok and verify_token_candidate(query_tok, expected_token):
        return True, "ok"
    return False, "Missing or invalid dashboard authentication token."


def _get_preview_hmac_key(home_dir: Path) -> bytes:
    key_file = home_dir / ".sentinel_key"
    if key_file.exists():
        try:
            raw = key_file.read_bytes()
            if len(raw) >= 16:
                return hashlib.sha256(b"hermclaw-preview:" + raw).digest()
        except OSError:
            pass
    key_file.parent.mkdir(parents=True, exist_ok=True)
    raw = secrets.token_bytes(32)
    try:
        key_file.write_bytes(raw)
        _apply_owner_only_perms(key_file)
    except OSError:
        pass
    return hashlib.sha256(b"hermclaw-preview:" + raw).digest()


def sign_preview_dir(parent_dir: Path, home_dir: Optional[Path] = None) -> str:
    """Create an HMAC-signed urlsafe preview directory token."""
    resolved_home = home_dir or resolve_dashboard_home()
    b64 = base64.urlsafe_b64encode(str(parent_dir.resolve()).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_get_preview_hmac_key(resolved_home), b64.encode("ascii"), hashlib.sha256).hexdigest()[:24]
    return f"{b64}.{sig}"


def verify_preview_dir(dir_token: str, home_dir: Optional[Path] = None) -> Path:
    """Verify HMAC signature and decode preview directory token."""
    if "." not in dir_token:
        raise PermissionError("Unsigned or malformed preview token.")
    b64, sig = dir_token.rsplit(".", 1)
    if not b64 or not sig:
        raise PermissionError("Invalid preview token format.")
    resolved_home = home_dir or resolve_dashboard_home()
    expected_sig = hmac.new(_get_preview_hmac_key(resolved_home), b64.encode("ascii"), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected_sig):
        raise PermissionError("Forged or invalid preview token signature.")
    pad = "=" * (-len(b64) % 4)
    decoded = base64.urlsafe_b64decode(b64 + pad).decode("utf-8")
    return Path(decoded).resolve()


def is_safe_artifact_path(
    target_path: Path,
    *,
    home_dir: Path,
    registered_dirs: set[str],
    extra_roots: Optional[list[Path]] = None,
) -> tuple[bool, str]:
    """Validate that an artifact path is non-sensitive and within approved preview roots."""
    try:
        target = target_path.resolve()
    except OSError as exc:
        return False, f"Unresolvable path: {exc}"

    protected, reason = is_protected_path(str(target))
    if protected:
        return False, reason

    lower_name = target.name.lower()
    if lower_name in {".env", ".sentinel_key", "sentinel.db", "sentinel.db-wal", "sentinel.db-shm"}:
        return False, f"Sensitive file access denied: {target.name}"

    from hermclaw.cli_installer import is_safe_workspace_cwd

    allowed_roots: list[Path] = [home_dir.resolve()]
    if is_safe_workspace_cwd(Path.cwd()):
        allowed_roots.append(Path.cwd().resolve())
    user_profile = os.environ.get("USERPROFILE") or str(Path.home())
    for desktop in (Path(user_profile) / "OneDrive" / "Desktop", Path(user_profile) / "Desktop"):
        try:
            allowed_roots.append(desktop.resolve())
        except OSError:
            pass
    for er in extra_roots or []:
        try:
            allowed_roots.append(er.resolve())
        except OSError:
            pass

    for root in allowed_roots:
        try:
            if target.is_relative_to(root):
                return True, "ok"
        except Exception:
            pass

    parent_key = str(target.parent.resolve()).lower()
    if parent_key in registered_dirs:
        return True, "ok"

    return False, f"Path '{target}' is outside approved artifact roots. Resolve the artifact first."


class SentinelHub:
    """Thread-safe WebSocket broadcaster for live SENTINEL telemetry & approvals."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def register(self, ws: WebSocket) -> None:
        self._clients.add(ws)
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def unregister(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def _send_all(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        text = json.dumps(payload, default=str)
        for client in list(self._clients):
            try:
                await client.send_text(text)
            except Exception:
                dead.append(client)
        for ws in dead:
            self._clients.discard(ws)

    def broadcast(self, payload: dict[str, Any]) -> None:
        if not self._clients:
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is not None:
            running_loop.create_task(self._send_all(payload))
        elif self._loop is not None and not self._loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._send_all(payload), self._loop)


def get_or_create_sentinel(svc: Any, hub: Optional[SentinelHub] = None) -> SentinelGateway:
    """Return active runtime's SentinelGateway or a DB-backed instance matching current home."""
    spend_getter = getattr(svc, "get_budget_status", None)
    hub = hub or getattr(svc, "_sentinel_hub", None)
    runtime = getattr(svc, "_runtime", None)
    if runtime is not None and getattr(runtime, "sentinel", None) is not None:
        sen = runtime.sentinel
        if hub is not None and getattr(sen, "event_listener", None) is None:
            sen.event_listener = hub.broadcast
        if getattr(sen, "alert_notifier", None) is not None:
            sen.alert_notifier.attach_gateway(sen, spend_getter=spend_getter)
        return sen

    home = resolve_dashboard_home(svc)
    expected_db = (home / "sentinel.db").resolve()
    cached: Optional[SentinelGateway] = getattr(svc, "_sentinel_fallback", None)
    if cached is not None:
        try:
            if cached.store.db_path.resolve() == expected_db:
                if hub is not None and cached.event_listener is None:
                    cached.event_listener = hub.broadcast
                if getattr(cached, "alert_notifier", None) is not None:
                    cached.alert_notifier.attach_gateway(cached, spend_getter=spend_getter)
                return cached
        except Exception:
            pass
        try:
            cached.store.close()
        except Exception:
            pass

    cfg_path = getattr(svc, "config_path", None)
    cfg = HermclawConfig()
    if cfg_path:
        try:
            loaded = load_config(cfg_path)
            if loaded.config is not None:
                cfg = loaded.config
        except Exception:
            pass

    store = SentinelStore(db_path=expected_db, key_path=home / ".sentinel_key")
    sen = SentinelGateway(
        store=store,
        filesystem_scope=cfg.tools.filesystem_scope,
        file_policy=FileAccessPolicy.from_config(
            cfg.tools,
            workspace_dir=getattr(svc, "workspace_dir", None),
        ),
        shell_enabled=cfg.tools.shell_enabled,
        network_enabled=cfg.tools.network_enabled and (cfg.tools.websearch.mode != "off"),
        opa_url=cfg.sentinel.opa.url if cfg.sentinel.opa.enabled else None,
        opa_fail_closed=cfg.sentinel.opa.fail_closed,
        intent_lock_ttl_seconds=float(cfg.sentinel.intent_lock_ttl_seconds),
        approval_timeout_seconds=float(cfg.sentinel.approval_timeout_seconds),
        approval_gate_mode=cfg.tools.approvals.mode,
        protected_paths=list(cfg.sentinel.protected_paths),
        budget_settings=BudgetSettings(
            daily_limit_usd=cfg.sentinel.budget.daily_limit_usd,
            monthly_limit_usd=cfg.sentinel.budget.monthly_limit_usd,
            per_turn_warn_usd=cfg.sentinel.budget.per_turn_warn_usd,
            warn_at_percent=cfg.sentinel.budget.warn_at_percent,
            pause_on_limit=cfg.sentinel.budget.pause_on_limit,
            spike_multiplier=cfg.sentinel.budget.spike_multiplier,
        ),
        alert_settings=AlertSettings(
            enabled=cfg.sentinel.alerts.enabled,
            notify_on_block=cfg.sentinel.alerts.notify_on_block,
            notify_on_emergency=cfg.sentinel.alerts.notify_on_emergency,
            notify_on_budget=cfg.sentinel.alerts.notify_on_budget,
            notify_on_approval=cfg.sentinel.alerts.notify_on_approval,
            remote_control_enabled=cfg.sentinel.alerts.remote_control_enabled,
            telegram_chat_id=cfg.sentinel.alerts.telegram_chat_id,
            telegram_bot_token_env=cfg.sentinel.alerts.telegram_bot_token_env,
            discord_webhook_url_env=cfg.sentinel.alerts.discord_webhook_url_env,
            slack_webhook_url_env=cfg.sentinel.alerts.slack_webhook_url_env,
            custom_webhook_url_env=cfg.sentinel.alerts.custom_webhook_url_env,
            min_risk_score=cfg.sentinel.alerts.min_risk_score,
        ),
        home_provider=lambda: resolve_dashboard_home(svc),
        thresholds=BehaviorThresholds(
            low_risk=cfg.sentinel.thresholds.low_risk,
            suspicious=cfg.sentinel.thresholds.suspicious,
            high_risk=cfg.sentinel.thresholds.high_risk,
            critical=cfg.sentinel.thresholds.critical,
        ),
        enable_behavior=cfg.sentinel.enabled,
        enable_memory_guard=cfg.sentinel.enabled and cfg.sentinel.memory_protection_enabled,
        enable_recovery=cfg.sentinel.enabled and cfg.sentinel.reversible_snapshots_enabled,
        enable_agent_isolation=cfg.sentinel.enabled and cfg.sentinel.strict_subagent_isolation,
    )
    if hub is not None:
        sen.event_listener = hub.broadcast
    if getattr(sen, "alert_notifier", None) is not None:
        sen.alert_notifier.attach_gateway(sen, spend_getter=spend_getter)
    setattr(svc, "_sentinel_fallback", sen)
    return sen


def _build_status_payload(sentinel: SentinelGateway) -> dict[str, Any]:
    emergency = sentinel.emergency_controller.get_state() if sentinel.emergency_controller else {}
    pending = sentinel.store.list_approvals(status="pending", limit=200)
    locks = sentinel.store.list_intent_locks(active_only=True, limit=100)
    rules = sentinel.store.list_permission_rules(enabled_only=False)
    open_incidents = sentinel.store.list_incidents(resolved=False, limit=100)
    agents = sentinel.agent_isolation.list_identities(limit=100) if sentinel.agent_isolation else []
    recent_events = sentinel.store.query_audit_events(limit=50)
    chain = sentinel.store.verify_audit_chain()
    blocked_recent = sum(1 for e in recent_events if e.get("authorization_result") == "deny")
    max_risk = max((int(e.get("risk_score") or 0) for e in recent_events), default=0)

    thresholds: dict[str, int] = {"low_risk": 20, "suspicious": 40, "high_risk": 60, "critical": 80}
    if sentinel.behavior_detector is not None:
        th = sentinel.behavior_detector.thresholds
        thresholds = {
            "low_risk": th.low_risk,
            "suspicious": th.suspicious,
            "high_risk": th.high_risk,
            "critical": th.critical,
        }

    return {
        "active": True,
        "approval_mode": sentinel.approval_gate_mode,
        "policy_epoch": sentinel.policy_epoch,
        "protected_paths": list(sentinel.permissions.protected_paths),
        "task_grants_count": sum(len(v) for v in sentinel._task_grants.values()),
        "emergency": emergency,
        "thresholds": thresholds,
        "counts": {
            "pending_approvals": len(pending),
            "active_locks": len(locks),
            "permission_rules": len(rules),
            "open_incidents": len(open_incidents),
            "agents": len(agents),
            "blocked_recent": blocked_recent,
            "audit_events_verified": chain.get("count", 0),
            "live_processes": (
                sentinel.emergency_controller.list_live_processes()["process_count"]
                if sentinel.emergency_controller
                else 0
            ),
        },
        "max_recent_risk": max_risk,
        "audit_chain": chain,
        "opa_enabled": sentinel.permissions.opa.enabled,
        "security_pin": {
            "configured": sentinel.store.has_security_pin(),
            "require_pin_for_critical": sentinel.store.is_pin_required_for_critical(),
            "require_pin_for_owner": sentinel.store.is_pin_required_for_owner(),
        },
    }


def attach_sentinel_routes(
    app: FastAPI,
    svc: Any,
    hub: SentinelHub,
    token_getter: Callable[[], str],
) -> None:
    """Attach Authentication & /api/sentinel/* + /ws/sentinel endpoints to Dashboard FastAPI app."""

    @app.get("/api/auth/status")
    async def get_auth_status(request: Request) -> dict[str, Any]:
        expected = token_getter()
        return {
            "auth_required": True,
            "authenticated": authorize_http_request(request, expected),
        }

    @app.post("/api/auth/session")
    async def create_auth_session(req: AuthSessionRequest) -> JSONResponse:
        expected = token_getter()
        if not verify_token_candidate(req.token, expected):
            raise HTTPException(status_code=401, detail="Invalid operator token.")
        resp = JSONResponse({"authenticated": True})
        resp.set_cookie(
            key="hermclaw_session",
            value=session_cookie_value(expected),
            httponly=True,
            samesite="strict",
            path="/",
            max_age=86400,
        )
        return resp

    @app.post("/api/auth/logout")
    async def logout_auth_session() -> JSONResponse:
        resp = JSONResponse({"authenticated": False})
        resp.delete_cookie("hermclaw_session", path="/")
        return resp

    @app.get("/api/sentinel/status")
    async def get_sentinel_status() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        return _build_status_payload(sentinel)

    @app.get("/api/sentinel/intent-locks")
    async def list_sentinel_intent_locks(active_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        sentinel = get_or_create_sentinel(svc, hub)
        locks = sentinel.store.list_intent_locks(active_only=active_only, limit=limit)
        out: list[dict[str, Any]] = []
        for lk in locks:
            d = lk.model_dump()
            d["signature_valid"] = sentinel.intent_locks.verify_lock(lk)
            out.append(d)
        return out

    @app.post("/api/sentinel/intent-locks/{lock_id}/revoke")
    async def revoke_sentinel_intent_lock(lock_id: str) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        revoked = sentinel.intent_locks.revoke(lock_id, reason="Revoked by operator via dashboard")
        if revoked is None:
            raise HTTPException(status_code=404, detail=f"Intent lock '{lock_id}' not found.")
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "intent_lock_revoked", "lock_id": lock_id})
        return {"ok": True, "lock_id": lock_id, "status": revoked.status}

    @app.get("/api/sentinel/permissions/rules")
    async def list_sentinel_rules() -> list[dict[str, Any]]:
        sentinel = get_or_create_sentinel(svc, hub)
        return [r.model_dump() for r in sentinel.store.list_permission_rules(enabled_only=False)]

    @app.post("/api/sentinel/permissions/rules")
    async def save_sentinel_rule(req: PermissionRuleRequest) -> dict[str, Any]:
        if req.effect not in ("allow", "deny", "require_approval"):
            raise HTTPException(status_code=400, detail="effect must be allow, deny, or require_approval.")
        sentinel = get_or_create_sentinel(svc, hub)
        rule = PermissionRule(
            rule_id=req.rule_id or f"rule_{secrets.token_hex(5)}",
            priority=req.priority,
            effect=req.effect,
            principal_pattern=req.principal_pattern,
            tool_pattern=req.tool_pattern,
            action_pattern=req.action_pattern,
            resource_pattern=req.resource_pattern,
            conditions=req.conditions,
            enabled=req.enabled,
            created_by="dashboard-operator",
        )
        sentinel.store.save_permission_rule(rule)
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "permission_rule_saved", "rule": rule.model_dump()})
        return {"ok": True, "rule": rule.model_dump()}

    @app.delete("/api/sentinel/permissions/rules/{rule_id}")
    async def delete_sentinel_rule(rule_id: str) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        ok = sentinel.store.delete_permission_rule(rule_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Permission rule '{rule_id}' not found.")
        sentinel.bump_policy_epoch()
        return {"ok": True, "deleted": rule_id}

    @app.get("/api/sentinel/approvals")
    async def list_sentinel_approvals(status: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        sentinel = get_or_create_sentinel(svc, hub)
        reqs = sentinel.store.list_approvals(status=status or None, limit=limit)
        out: list[dict[str, Any]] = []
        for r in reqs:
            d = r.model_dump()
            if r.status == "pending" and r.requires_pin and not d.get("pin_hint"):
                d["pin_hint"] = sentinel.get_approval_pin_hint(r.approval_id)
            out.append(d)
        return out

    @app.post("/api/sentinel/approvals/{approval_id}/decide")
    async def decide_sentinel_approval(approval_id: str, req: ApprovalDecisionRequest) -> dict[str, Any]:
        if req.decided_by.startswith(("agent:", "llm:", "sub_", "tool:")):
            raise HTTPException(status_code=403, detail="Agents cannot approve SENTINEL approval requests.")
        clean_scope = str(req.scope or "once").strip().lower()
        if clean_scope not in ("once", "task", "always"):
            raise HTTPException(status_code=400, detail="scope must be once, task, or always.")
        sentinel = get_or_create_sentinel(svc, hub)
        ok, msg = sentinel.verify_and_resolve_approval(
            approval_id,
            approved=req.approved,
            pin=req.pin,
            new_pin=req.new_pin,
            decided_by=req.decided_by,
            scope=clean_scope,
            allow_set_new_pin=True,
        )
        if not ok:
            low = msg.lower()
            if "not found" in low:
                raise HTTPException(status_code=404, detail=msg)
            if "pin" in low or "attempt" in low or "locked" in low:
                raise HTTPException(status_code=403, detail=msg)
            raise HTTPException(status_code=400, detail=msg)
        hub.broadcast({
            "type": "approval_resolved",
            "approval_id": approval_id,
            "approved": req.approved,
            "scope": clean_scope,
        })
        if req.new_pin:
            hub.broadcast({
                "type": "security_pin_updated",
                "configured": sentinel.store.has_security_pin(),
                "require_pin_for_critical": sentinel.store.is_pin_required_for_critical(),
            })
        return {"ok": True, "approval_id": approval_id, "approved": req.approved, "scope": clean_scope}

    @app.get("/api/sentinel/audit")
    async def query_sentinel_audit(
        limit: int = 100,
        decision: Optional[str] = None,
        risk_level: Optional[str] = None,
        tool_name: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        events = sentinel.store.query_audit_events(
            limit=limit,
            authorization_result=decision or None,
            risk_level=risk_level or None,
            tool_name=tool_name or None,
            agent_id=agent_id or None,
        )
        return {"events": events, "count": len(events)}

    @app.get("/api/sentinel/audit/verify")
    async def verify_sentinel_audit() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        return sentinel.store.verify_audit_chain()

    @app.get("/api/sentinel/incidents")
    async def list_sentinel_incidents(resolved: Optional[bool] = None, limit: int = 100) -> list[dict[str, Any]]:
        sentinel = get_or_create_sentinel(svc, hub)
        return sentinel.store.list_incidents(resolved=resolved, limit=limit)

    @app.post("/api/sentinel/incidents/{incident_id}/resolve")
    async def resolve_sentinel_incident(
        incident_id: str, req: IncidentResolveRequest = IncidentResolveRequest()
    ) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        ok = sentinel.store.resolve_incident(incident_id, resolved_by=req.resolved_by)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Incident '{incident_id}' not found.")
        hub.broadcast({"type": "incident_resolved", "incident_id": incident_id})
        return {"ok": True, "incident_id": incident_id}

    @app.get("/api/sentinel/agents")
    async def list_sentinel_agents(limit: int = 100) -> list[dict[str, Any]]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.agent_isolation:
            return []
        return sentinel.agent_isolation.list_identities(limit=limit)

    @app.post("/api/sentinel/agents/{agent_id}/terminate")
    async def terminate_sentinel_agent(agent_id: str, req: TerminateAgentRequest = TerminateAgentRequest()) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.agent_isolation:
            raise HTTPException(status_code=400, detail="Agent isolation engine disabled.")
        ok = sentinel.agent_isolation.terminate_agent(agent_id, reason=req.reason)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found.")
        hub.broadcast({"type": "agent_terminated", "agent_id": agent_id})
        return {"ok": True, "agent_id": agent_id, "status": "terminated"}

    @app.get("/api/sentinel/memory/history")
    async def get_sentinel_memory_history(store_name: Optional[str] = None, limit: int = 50) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.memory_guard:
            return {"revisions": [], "provenance": []}
        return sentinel.memory_guard.get_history(store_name=store_name or None, limit=limit)

    @app.post("/api/sentinel/memory/rollback")
    async def rollback_sentinel_memory(req: MemoryRollbackRequest) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.memory_guard:
            raise HTTPException(status_code=400, detail="Memory protection engine disabled.")
        paths = svc.pm.ensure_profile(svc.profile)
        runtime = getattr(svc, "_runtime", None)
        vm = getattr(runtime, "vector_memory", None) if runtime is not None else None
        res = sentinel.memory_guard.rollback_revision(
            req.revision_id,
            identity_paths_map={
                "user_md": paths.user_md,
                "memory_md": paths.memory_md,
                "soul_md": paths.soul_md,
            },
            vector_memory=vm,
            operator="dashboard-operator",
        )
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("error") or "Rollback failed.")
        hub.broadcast({"type": "memory_rolled_back", "revision_id": req.revision_id})
        return res

    @app.post("/api/sentinel/memory/{record_id}/quarantine")
    async def quarantine_sentinel_memory(record_id: str, req: MemoryQuarantineRequest) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.memory_guard:
            raise HTTPException(status_code=400, detail="Memory protection engine disabled.")
        ok = sentinel.memory_guard.set_quarantine(record_id, req.quarantined, operator="dashboard-operator")
        if not ok:
            raise HTTPException(status_code=404, detail=f"Memory provenance record '{record_id}' not found.")
        return {"ok": True, "record_id": record_id, "quarantined": req.quarantined}

    @app.get("/api/sentinel/recovery/snapshots")
    async def list_sentinel_snapshots(limit: int = 50) -> list[dict[str, Any]]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.reversible_engine:
            return []
        return sentinel.reversible_engine.list_snapshots(limit=limit)

    @app.post("/api/sentinel/recovery/snapshots/{snapshot_id}/rollback")
    async def rollback_sentinel_snapshot(snapshot_id: str) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.reversible_engine:
            raise HTTPException(status_code=400, detail="Reversible action engine disabled.")
        res = sentinel.reversible_engine.rollback_snapshot(snapshot_id, triggered_by="dashboard-operator")
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("error") or "Snapshot rollback failed.")
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "snapshot_rolled_back", "snapshot_id": snapshot_id})
        return res

    @app.get("/api/sentinel/recovery/snapshots/{snapshot_id}/diff")
    async def diff_sentinel_snapshot(snapshot_id: str) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.reversible_engine:
            raise HTTPException(status_code=400, detail="Reversible action engine disabled.")
        res = sentinel.reversible_engine.get_snapshot_diff(snapshot_id)
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("error") or "Snapshot not found.")
        return res

    @app.get("/api/sentinel/memory/revisions/{revision_id}/diff")
    async def diff_sentinel_memory_revision(revision_id: int) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.memory_guard:
            raise HTTPException(status_code=400, detail="Memory protection engine disabled.")
        res = sentinel.memory_guard.get_revision_diff(revision_id)
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("error") or "Memory revision not found.")
        return res

    @app.get("/api/sentinel/processes")
    async def list_sentinel_processes() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.emergency_controller:
            return {"processes": [], "process_count": 0, "active_tasks": [], "task_count": 0}
        return sentinel.emergency_controller.list_live_processes()

    @app.post("/api/sentinel/processes/{pid}/stop")
    async def stop_sentinel_process(pid: int, req: StopProcessRequest = StopProcessRequest()) -> dict[str, Any]:
        if req.stopped_by.startswith(("agent:", "llm:", "sub_", "tool:")):
            raise HTTPException(status_code=403, detail="Agents cannot stop monitored processes via dashboard.")
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.emergency_controller:
            raise HTTPException(status_code=400, detail="Emergency controller unavailable.")
        res = sentinel.emergency_controller.stop_process(pid, authorized_by=req.stopped_by)
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=res.get("error") or f"Process {pid} not found.")
        hub.broadcast({"type": "process_stopped", **res})
        return res

    @app.get("/api/sentinel/sandbox-network")
    async def get_sentinel_sandbox_network() -> dict[str, Any]:
        return svc.get_sandbox_network()

    @app.post("/api/sentinel/sandbox-network")
    async def set_sentinel_sandbox_network(req: SandboxNetworkRequest) -> dict[str, Any]:
        try:
            res = svc.set_sandbox_network(isolated=req.isolated, network=req.network)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        hub.broadcast({"type": "sandbox_network_updated", **res})
        return {"ok": True, **res}

    @app.post("/api/sentinel/emergency/kill-switch")
    async def toggle_sentinel_kill_switch(req: KillSwitchRequest) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.emergency_controller:
            raise HTTPException(status_code=400, detail="Emergency controller unavailable.")
        if req.active:
            state = sentinel.emergency_controller.activate_kill_switch(
                reason=req.reason,
                triggered_by="dashboard-operator",
            )
        else:
            state = sentinel.emergency_controller.resume(
                authorized_by="dashboard-operator",
                reason=req.reason or "Resumed via dashboard",
            )
            if sentinel.behavior_detector is not None:
                sentinel.behavior_detector.clear_windows()
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "emergency_state", "emergency": state})
        return {"ok": True, "emergency": state}

    @app.post("/api/sentinel/emergency/contain")
    async def trigger_sentinel_containment(req: ContainRequest) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.emergency_controller:
            raise HTTPException(status_code=400, detail="Emergency controller unavailable.")
        state = sentinel.emergency_controller.contain(
            reason=req.reason,
            suspended_tools=req.suspended_tools,
            freeze_memory=req.freeze_memory,
            lock_network=req.lock_network,
            triggered_by="dashboard-operator",
        )
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "emergency_state", "emergency": state})
        return {"ok": True, "emergency": state}

    @app.post("/api/sentinel/emergency/resume")
    async def resume_sentinel_operations(req: ResumeRequest = ResumeRequest()) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        if not sentinel.emergency_controller:
            raise HTTPException(status_code=400, detail="Emergency controller unavailable.")
        state = sentinel.emergency_controller.resume(
            authorized_by="dashboard-operator",
            reason=req.reason or "Resumed via dashboard",
            restore_network=True,
        )
        if sentinel.behavior_detector is not None:
            sentinel.behavior_detector.clear_windows()
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "emergency_state", "emergency": state})
        return {"ok": True, "emergency": state}

    @app.get("/api/sentinel/approval-mode")
    async def get_sentinel_approval_mode() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        info = svc.get_approval_mode() if hasattr(svc, "get_approval_mode") else {
            "mode": sentinel.approval_gate_mode,
            "enabled": sentinel.approval_gate_mode != "off",
        }
        return info

    @app.post("/api/sentinel/approval-mode")
    async def set_sentinel_approval_mode(req: ApprovalModeRequest) -> dict[str, Any]:
        target_mode = req.mode
        if target_mode is None and req.enabled is not None:
            target_mode = "smart" if req.enabled else "off"
        if not target_mode:
            raise HTTPException(status_code=400, detail="Provide either 'mode' (manual|smart|off) or 'enabled' (bool).")
        try:
            result = svc.set_approval_mode(target_mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sentinel = get_or_create_sentinel(svc, hub)
        sentinel.approval_gate_mode = result["mode"]
        sentinel.bump_policy_epoch()
        hub.broadcast({"type": "approval_mode_changed", "mode": result["mode"], "enabled": result["enabled"]})
        return {"ok": True, **result}

    @app.get("/api/sentinel/presets")
    async def list_sentinel_presets() -> dict[str, Any]:
        return svc.get_safety_presets()

    @app.post("/api/sentinel/presets/{preset_id}")
    async def apply_sentinel_preset(preset_id: str) -> dict[str, Any]:
        try:
            res = svc.apply_safety_preset(preset_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        hub.broadcast({"type": "preset_applied", **res})
        return {"ok": True, **res}

    @app.get("/api/sentinel/protected-paths")
    async def get_sentinel_protected_paths() -> dict[str, Any]:
        return {"paths": svc.get_protected_paths()}

    @app.post("/api/sentinel/protected-paths")
    async def update_sentinel_protected_paths(req: ProtectedPathsRequest) -> dict[str, Any]:
        current = svc.get_protected_paths()
        if req.paths is not None:
            next_paths = list(req.paths)
        else:
            next_paths = list(current)
            if req.add:
                val = str(req.add).strip()
                if val and val.lower() not in {p.lower() for p in next_paths}:
                    next_paths.append(val)
            if req.remove:
                rm_low = str(req.remove).strip().lower()
                next_paths = [p for p in next_paths if p.strip().lower() != rm_low]
        updated = svc.set_protected_paths(next_paths)
        hub.broadcast({"type": "protected_paths_updated", "paths": updated})
        return {"ok": True, "paths": updated}

    @app.get("/api/sentinel/pin")
    async def get_sentinel_pin_status() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        return {
            "configured": sentinel.store.has_security_pin(),
            "require_pin_for_critical": sentinel.store.is_pin_required_for_critical(),
            "require_pin_for_owner": sentinel.store.is_pin_required_for_owner(),
        }

    @app.post("/api/sentinel/pin")
    async def set_sentinel_pin_config(req: SecurityPinRequest) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        already_set = sentinel.store.has_security_pin()
        if req.require_pin_for_critical is False and already_set:
            if not req.current_pin or not sentinel.store.verify_security_pin(req.current_pin):
                raise HTTPException(
                    status_code=403,
                    detail="Current Security PIN is required to disable critical PIN protection.",
                )
        if req.pin is not None and req.pin.strip():
            if already_set:
                if not req.current_pin or not sentinel.store.verify_security_pin(req.current_pin):
                    raise HTTPException(status_code=403, detail="Current Security PIN is incorrect.")
            try:
                sentinel.store.set_security_pin(req.pin)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if req.require_pin_for_critical is not None:
            sentinel.store.set_pin_required_for_critical(bool(req.require_pin_for_critical))
        if req.require_pin_for_owner is not None:
            sentinel.store.set_pin_required_for_owner(bool(req.require_pin_for_owner))
        payload = {
            "ok": True,
            "configured": sentinel.store.has_security_pin(),
            "require_pin_for_critical": sentinel.store.is_pin_required_for_critical(),
            "require_pin_for_owner": sentinel.store.is_pin_required_for_owner(),
        }
        hub.broadcast({"type": "security_pin_updated", **payload})
        return payload

    @app.delete("/api/sentinel/pin")
    async def clear_sentinel_pin(request: Request, current_pin: Optional[str] = None) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        pin_val = current_pin
        if not pin_val:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    pin_val = body.get("current_pin") or body.get("pin")
            except Exception:
                pin_val = None
        if sentinel.store.has_security_pin():
            if not pin_val or not sentinel.store.verify_security_pin(str(pin_val)):
                raise HTTPException(status_code=403, detail="Current Security PIN is required to remove the PIN.")
        sentinel.store.clear_security_pin()
        payload = {
            "ok": True,
            "configured": sentinel.store.has_security_pin(),
            "require_pin_for_critical": sentinel.store.is_pin_required_for_critical(),
            "require_pin_for_owner": sentinel.store.is_pin_required_for_owner(),
        }
        hub.broadcast({"type": "security_pin_updated", **payload})
        return payload

    @app.get("/api/sentinel/budget")
    async def get_sentinel_budget() -> dict[str, Any]:
        return await svc.get_budget_status()

    @app.post("/api/sentinel/budget")
    async def update_sentinel_budget(req: BudgetSettingsRequest) -> dict[str, Any]:
        try:
            svc.update_budget_settings(req.model_dump(), fields_set=set(req.model_fields_set))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        status = await svc.get_budget_status()
        hub.broadcast({"type": "budget_updated", "budget": status})
        return {"ok": True, **status}

    @app.get("/api/sentinel/thresholds")
    async def get_sentinel_thresholds() -> dict[str, int]:
        return svc.get_thresholds()

    @app.post("/api/sentinel/thresholds")
    async def update_sentinel_thresholds(req: ThresholdsRequest) -> dict[str, Any]:
        try:
            thresholds = svc.update_thresholds(
                low_risk=req.low_risk,
                suspicious=req.suspicious,
                high_risk=req.high_risk,
                critical=req.critical,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        hub.broadcast({"type": "thresholds_updated", "thresholds": thresholds})
        return {"ok": True, "thresholds": thresholds}

    @app.get("/api/sentinel/alerts")
    async def get_sentinel_alerts() -> dict[str, Any]:
        return svc.get_alerts_settings()

    @app.post("/api/sentinel/alerts")
    async def update_sentinel_alerts(req: AlertSettingsRequest, request: Request) -> dict[str, Any]:
        try:
            status = svc.update_alerts_settings(
                req.model_dump(),
                fields_set=set(req.model_fields_set),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        sentinel = get_or_create_sentinel(svc, hub)
        lifespan_active = bool(getattr(request.app.state, "sentinel_lifespan_active", False))
        if getattr(sentinel, "alert_notifier", None) is not None:
            await sentinel.alert_notifier.sync_polling(active=lifespan_active)
            status = sentinel.alert_notifier.get_status()
        hub.broadcast({"type": "alerts_updated", "alerts": status})
        return {"ok": True, **status}

    @app.post("/api/sentinel/alerts/poll-once")
    async def poll_sentinel_alerts_once() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        return await sentinel.alert_notifier.poll_telegram_once(timeout=0)

    @app.post("/api/sentinel/alerts/telegram/verify")
    async def verify_sentinel_telegram(req: Optional[TelegramVerifyRequest] = None) -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        tok = req.telegram_bot_token if req is not None else None
        return await sentinel.alert_notifier.verify_and_detect_telegram(bot_token_override=tok)

    @app.post("/api/sentinel/alerts/test")
    async def test_sentinel_alerts() -> dict[str, Any]:
        sentinel = get_or_create_sentinel(svc, hub)
        return await sentinel.alert_notifier.send_test_alert()

    @app.get("/api/sentinel/report")
    async def export_sentinel_report(format: str = "json", limit: int = 500) -> Response:
        sentinel = get_or_create_sentinel(svc, hub)
        fmt = str(format or "json").strip().lower()
        if fmt == "csv":
            csv_text = sentinel.store.export_security_report_csv(limit=limit)
            return Response(
                content=csv_text,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="hermclaw-security-report.csv"'},
            )
        if fmt == "json":
            report = sentinel.store.export_security_report(limit=limit)
            return Response(
                content=json.dumps(report, indent=2, default=str),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="hermclaw-security-report.json"'},
            )
        raise HTTPException(status_code=400, detail="Unsupported format. Use 'json' or 'csv'.")

    @app.websocket("/ws/sentinel")
    async def ws_sentinel(websocket: WebSocket) -> None:
        ok, reason = authorize_websocket(websocket, token_getter())
        if not ok:
            await websocket.close(code=4401, reason=reason[:120])
            return
        await websocket.accept()
        hub.register(websocket)
        try:
            sentinel = get_or_create_sentinel(svc, hub)
            await websocket.send_json({"type": "sentinel_snapshot", "status": _build_status_payload(sentinel)})
            while True:
                msg = await websocket.receive_json()
                if isinstance(msg, dict) and msg.get("type") == "ping":
                    await websocket.send_json({"type": "pong", "ts": time.time()})
                elif isinstance(msg, dict) and msg.get("type") == "refresh":
                    sentinel = get_or_create_sentinel(svc, hub)
                    await websocket.send_json({"type": "sentinel_snapshot", "status": _build_status_payload(sentinel)})
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            hub.unregister(websocket)
