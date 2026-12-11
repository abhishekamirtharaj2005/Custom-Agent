"""SENTINEL Security Gateway: independent pre/post mediation choke point."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from typing import Any, Callable, Coroutine, Optional

import structlog

from hermclaw.security.audit import get_audit_logger
from hermclaw.security.file_policy import FileAccessPolicy
from hermclaw.security.url_safety import UnsafeURLError, is_loopback_http_url, validate_url
from hermclaw.security.web_policy import WebSearchPolicy
from hermclaw.sentinel.alerts import AlertNotifier, AlertSettings
from hermclaw.sentinel.agent_isolation import AgentIsolationManager
from hermclaw.sentinel.behavior import BehaviorThresholds, BehavioralDeviationDetector
from hermclaw.sentinel.budget import BudgetGuard, BudgetSettings
from hermclaw.sentinel.emergency import EmergencyController
from hermclaw.sentinel.intent_lock import IntentLockEngine
from hermclaw.sentinel.memory_guard import MemoryGuard
from hermclaw.sentinel.models import (
    TRUST_RANK,
    ApprovalRequest,
    ExecutionContext,
    GatewayDecision,
    IntentLock,
    TrustDNA,
    TrustLevel,
    get_current_context,
)
from hermclaw.sentinel.permissions import (
    PermissionEngine,
    classify_operation,
    extract_all_strings,
    is_protected_path,
)
from hermclaw.sentinel.pin_auth import (
    PinAttemptTracker,
    generate_one_time_pin,
    hash_pin,
    inspect_pin_protected_action,
    verify_pin_hash,
)
from hermclaw.sentinel.recovery import ReversibleActionEngine
from hermclaw.sentinel.store import SentinelStore, sanitize_for_log
from hermclaw.sentinel.trust_dna import TrustDNAEngine

logger = structlog.get_logger(__name__)

InteractiveApprover = Callable[[ApprovalRequest], Coroutine[Any, Any, bool]]


def _humanize_block_reason(policy_applied: str, reason: str, decision: str) -> str:
    """Translate technical policy block metadata into plain everyday English."""
    pol = (policy_applied or "").lower()
    if decision == "contained" or pol.startswith("emergency") or pol.startswith("behavior"):
        return f"Paused automatically because unusual or risky activity triggered safety protection ({reason})."
    if "protected_path" in pol:
        return "Stopped because this target is inside a locked/private folder or contains sensitive secrets."
    if "hardline" in pol or "ssrf" in pol:
        return "Stopped by a non-negotiable core safety rule that blocks dangerous system or private-network actions."
    if "intent_lock" in pol:
        return "Stopped because this action was outside what you originally asked the AI to do for this task."
    if "permission_rule" in pol:
        return "Stopped by one of your custom Allow/Block rules."
    if "agent_isolation" in pol:
        return "Stopped because this helper agent does not have permission to use that tool."
    if "web_policy" in pol:
        return "Stopped because website access rules do not allow visiting this domain."
    return reason or "Blocked by SENTINEL safety checks."


class SentinelGateway:
    """Central SENTINEL enforcement engine sitting outside the LLM."""

    def __init__(
        self,
        *,
        store: Optional[SentinelStore] = None,
        web_policy: Optional[WebSearchPolicy] = None,
        file_policy: Optional[FileAccessPolicy] = None,
        filesystem_scope: Optional[str] = None,
        shell_enabled: bool = True,
        network_enabled: bool = True,
        opa_url: Optional[str] = None,
        opa_fail_closed: bool = True,
        intent_lock_ttl_seconds: float = 1800.0,
        approval_timeout_seconds: float = 120.0,
        interactive_approver: Optional[InteractiveApprover] = None,
        approval_gate_mode: str = "smart",
        thresholds: Optional[BehaviorThresholds] = None,
        protected_paths: Optional[list[str]] = None,
        budget_settings: Optional[BudgetSettings] = None,
        alert_settings: Optional[AlertSettings] = None,
        home_provider: Optional[Callable[[], Any]] = None,
        enable_behavior: bool = True,
        enable_memory_guard: bool = True,
        enable_recovery: bool = True,
        enable_agent_isolation: bool = True,
    ) -> None:
        self.store = store or SentinelStore()
        self.trust_dna = TrustDNAEngine()
        self.intent_locks = IntentLockEngine(self.store, default_ttl_seconds=intent_lock_ttl_seconds)
        from hermclaw.sentinel.permissions import OpaPolicyAdapter

        opa_adapter = OpaPolicyAdapter(opa_url=opa_url, fail_closed=opa_fail_closed)
        self.permissions = PermissionEngine(
            filesystem_scope=filesystem_scope,
            web_policy=web_policy,
            file_policy=file_policy,
            shell_enabled=shell_enabled,
            network_enabled=network_enabled,
            opa_adapter=opa_adapter,
            protected_paths=protected_paths,
        )
        self.approval_timeout_seconds = float(approval_timeout_seconds)
        self.approval_gate_mode = approval_gate_mode
        self._interactive_approver = interactive_approver
        self._pending_futures: dict[str, asyncio.Future[bool]] = {}
        self._approval_scopes: dict[str, str] = {}
        self._task_grants: dict[str, set[tuple[str, str]]] = {}
        self._task_pin_grants: dict[str, int] = {}
        self._task_pin_locks: dict[str, asyncio.Lock] = {}
        self._approval_taint_counts: dict[str, int] = {}
        self._active_turn_locks: dict[str, IntentLock] = {}
        self._turn_dna_chains: dict[str, list[TrustDNA]] = {}
        self._turn_new_taint_counts: dict[str, int] = {}
        self._task_approval_notifiers: dict[str, Callable[[ApprovalRequest], Coroutine[Any, Any, None]]] = {}
        self._otp_challenges: dict[str, str] = {}
        self._otp_display_hints: dict[str, str] = {}
        self._pin_tracker = PinAttemptTracker()
        self._policy_epoch: int = 1
        self.event_listener: Optional[Callable[[dict[str, Any]], Any]] = None

        self.agent_isolation: Optional[AgentIsolationManager] = (
            AgentIsolationManager(self.store) if enable_agent_isolation else None
        )
        self.emergency_controller: Optional[EmergencyController] = EmergencyController(
            self.store,
            web_policy=web_policy,
            agent_isolation=self.agent_isolation,
            notify_callback=self._emit_event,
        )
        self.behavior_detector: Optional[BehavioralDeviationDetector] = (
            BehavioralDeviationDetector(
                self.store,
                thresholds=thresholds,
                emergency_controller=self.emergency_controller,
            )
            if enable_behavior
            else None
        )
        self.memory_guard: Optional[MemoryGuard] = (
            MemoryGuard(
                self.store,
                trust_dna=self.trust_dna,
                emergency_controller=self.emergency_controller,
            )
            if enable_memory_guard
            else None
        )
        self.reversible_engine: Optional[ReversibleActionEngine] = (
            ReversibleActionEngine(self.store) if enable_recovery else None
        )
        self.budget_guard = BudgetGuard(
            self.store,
            settings=budget_settings,
            event_emitter=self._emit_event,
        )
        self.alert_notifier = (
            AlertNotifier(settings=alert_settings, home_provider=home_provider)
            if home_provider is not None
            else AlertNotifier(settings=alert_settings)
        )
        self.alert_notifier.attach_gateway(self)

    @property
    def policy_epoch(self) -> int:
        ws_ver = self.permissions.web_policy.version if self.permissions.web_policy is not None else 0
        return self._policy_epoch + ws_ver

    def bump_policy_epoch(self) -> None:
        self._policy_epoch += 1

    def set_interactive_approver(self, approver: Optional[InteractiveApprover]) -> None:
        self._interactive_approver = approver

    def update_web_policy(self, web_policy: Optional[WebSearchPolicy]) -> None:
        self.permissions.web_policy = web_policy
        if self.emergency_controller is not None:
            self.emergency_controller._web_policy = web_policy
        self.bump_policy_epoch()

    def update_file_policy(self, file_policy: Optional[FileAccessPolicy]) -> None:
        self.permissions.file_policy = file_policy
        self.bump_policy_epoch()

    def begin_task_lock(
        self,
        *,
        user_prompt: str,
        context: ExecutionContext,
        workspace: str,
        registered_tools: list[str],
        ttl_seconds: Optional[float] = None,
    ) -> IntentLock:
        """Create and bind an immutable signed IntentLock for a task/turn."""
        domains = []
        if self.permissions.web_policy is not None:
            domains = list(self.permissions.web_policy.active_allowlist())
        allowed_paths_override: Optional[list[str]] = None
        fp = self.permissions.file_policy
        if fp is not None and not context.workspace_scope:
            if fp.mode == "all":
                allowed_paths_override = []
            elif fp.mode == "selected":
                allowed_paths_override = list(fp.allowed_folders)
        lock = self.intent_locks.create_lock(
            user_prompt=user_prompt,
            context=context,
            workspace=workspace,
            all_registered_tools=registered_tools,
            allowed_domains=domains,
            allowed_paths_override=allowed_paths_override,
            ttl_seconds=ttl_seconds,
        )
        key = f"{context.session_id or 'default'}:{context.agent_id}"
        self._active_turn_locks[key] = lock
        while len(self._active_turn_locks) > 256:
            self._active_turn_locks.pop(next(iter(self._active_turn_locks)))
        context.intent_lock_id = lock.lock_id
        self.store.append_audit_event(
            profile=context.profile,
            agent_id=context.agent_id,
            principal_id=context.principal_id,
            task_id=context.task_id,
            session_id=context.session_id,
            tool_name=None,
            requested_action="intent_lock_created",
            target_resource=lock.lock_id,
            authorization_result="allow",
            risk_score=0,
            risk_level="normal",
            trust_classification=context.source_trust.value,
            policy_applied="intent_lock",
            execution_outcome="success",
            details={
                "objective": lock.objective[:160],
                "permitted_tools_count": len(lock.permitted_tools),
                "permitted_operations": lock.permitted_operations,
                "prohibited_operations": lock.prohibited_operations,
                "expires_at": lock.expires_at,
            },
        )
        self.bump_policy_epoch()
        return lock

    def get_active_lock(self, context: ExecutionContext) -> Optional[IntentLock]:
        if context.intent_lock_id:
            lock = self.store.get_intent_lock(context.intent_lock_id)
            if lock is not None:
                return lock
        key = f"{context.session_id or 'default'}:{context.agent_id}"
        return self._active_turn_locks.get(key)

    def _default_context(self) -> ExecutionContext:
        ctx = get_current_context()
        if ctx is not None:
            return ctx
        return ExecutionContext(
            principal_id="owner:local",
            agent_id="primary",
            profile="default",
            channel="direct",
            source_trust=TrustLevel.USER_AUTHORIZED,
            interactive_approver=(self._interactive_approver is not None),
        )

    def check_path_safety(self, path: str, *, operation: str = "write", context: Optional[ExecutionContext] = None) -> tuple[bool, str]:
        """Validate path against protected paths & active scope (used by SelfHealing, Vault, etc.)."""
        ctx = context or self._default_context()
        blocked, reason = is_protected_path(path, extra_protected=self.permissions.protected_paths)
        if blocked:
            self.store.append_audit_event(
                profile=ctx.profile,
                agent_id=ctx.agent_id,
                principal_id=ctx.principal_id,
                task_id=ctx.task_id,
                session_id=ctx.session_id,
                tool_name="path_guard",
                requested_action=operation,
                target_resource=path,
                authorization_result="deny",
                risk_score=90,
                risk_level="critical",
                trust_classification=ctx.source_trust.value,
                policy_applied="protected_path",
                execution_outcome="blocked",
                details={"reason": reason},
            )
            return False, reason

        fp = self.permissions.file_policy
        if fp is not None:
            fdec = fp.check_path(path, base_dir=ctx.workspace_scope, record_stats=False)
            if not fdec.allowed:
                return False, fdec.reason

        scope = ctx.workspace_scope or (None if fp is not None else self.permissions.filesystem_scope)
        if scope:
            from hermclaw.security.permissions import PathOutsideScopeError, ensure_within_scope

            try:
                ensure_within_scope(path, scope)
            except PathOutsideScopeError as exc:
                return False, str(exc)
        return True, ""

    def check_url_safety(self, url: str, *, allow_local_preview: bool = False) -> tuple[bool, str]:
        """Validate outbound URL across WebSearchPolicy and SSRF guards."""
        wp = self.permissions.web_policy
        is_local_prev = allow_local_preview and is_loopback_http_url(url)
        if wp is not None and not is_local_prev:
            dec = wp.is_url_allowed(
                url,
                for_fetch=True,
                allow_local_preview=False,
                check_ssrf=True,
                record_stats=False,
            )
            return dec.allowed, dec.reason
        if not self.permissions.network_enabled and not is_local_prev:
            return False, "Network access is disabled (`tools.network_enabled: false`)."
        if is_local_prev:
            return True, ""
        try:
            validate_url(url, allow_private=False)
            return True, ""
        except UnsafeURLError as exc:
            return False, str(exc)

    def register_task_approval_notifier(
        self,
        task_id: Optional[str],
        notifier: Callable[[ApprovalRequest], Coroutine[Any, Any, None]],
    ) -> None:
        if task_id:
            self._task_approval_notifiers[task_id] = notifier

    def unregister_task_approval_notifier(self, task_id: Optional[str]) -> None:
        if task_id:
            self._task_approval_notifiers.pop(task_id, None)

    def get_approval_pin_hint(self, approval_id: str) -> Optional[str]:
        return self._otp_display_hints.get(approval_id)

    def verify_approval_pin(
        self,
        approval_id: str,
        *,
        pin: Optional[str] = None,
        new_pin: Optional[str] = None,
        scope: str = "global",
        allow_set_new_pin: bool = False,
    ) -> tuple[bool, str]:
        """Verify Security PIN (saved PBKDF2 PIN or transient one-time confirmation PIN)."""
        locked, wait_s = self._pin_tracker.check_locked(scope)
        if locked:
            return (False, f"Too many wrong Security PIN attempts. Please wait {wait_s}s and try again.")

        candidate = str(pin if pin is not None else "").strip()
        if self.store.has_security_pin():
            if not candidate:
                return (False, "Security PIN is required to proceed.")
            if self.store.verify_security_pin(candidate):
                self._pin_tracker.reset(scope)
                return (True, "Security PIN verified.")
            rem, lock_s = self._pin_tracker.record_failure(scope)
            if lock_s > 0:
                return (False, f"Incorrect Security PIN. Locked for {lock_s}s after repeated failures.")
            return (False, f"Incorrect Security PIN ({rem} attempt(s) remaining).")

        if new_pin and allow_set_new_pin:
            try:
                self.store.set_security_pin(str(new_pin))
                self._pin_tracker.reset(scope)
                return (True, "Security PIN saved and verified.")
            except ValueError as exc:
                return (False, str(exc))

        otp_hash = self._otp_challenges.get(approval_id)
        if otp_hash and candidate:
            if verify_pin_hash(candidate, otp_hash):
                self._pin_tracker.reset(scope)
                return (True, "One-time confirmation PIN verified.")
            rem, lock_s = self._pin_tracker.record_failure(scope)
            if lock_s > 0:
                return (False, f"Incorrect confirmation PIN. Locked for {lock_s}s after repeated failures.")
            return (False, f"Incorrect confirmation PIN ({rem} attempt(s) remaining).")

        return (
            False,
            "Security PIN is required. Set a PIN in Dashboard → SENTINEL or enter the one-time confirmation code.",
        )

    def verify_and_resolve_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        pin: Optional[str] = None,
        new_pin: Optional[str] = None,
        decided_by: str = "operator",
        scope: str = "once",
        allow_set_new_pin: bool = False,
    ) -> tuple[bool, str]:
        """Verify Security PIN when required, then resolve pending ApprovalRequest."""
        reqs = self.store.list_approvals(status=None, limit=500)
        target = next((r for r in reqs if r.approval_id == approval_id), None)
        if target is None:
            return (False, f"Approval '{approval_id}' not found.")
        if target.status != "pending":
            return (False, f"Approval {approval_id} is already {target.status}.")

        if not approved:
            ok = self.resolve_approval(approval_id, approved=False, decided_by=decided_by, scope="once")
            self._otp_challenges.pop(approval_id, None)
            self._otp_display_hints.pop(approval_id, None)
            return (ok, "Denied." if ok else "Could not deny approval.")

        if target.requires_pin:
            pin_scope = decided_by or "global"
            pin_ok, pin_msg = self.verify_approval_pin(
                approval_id,
                pin=pin,
                new_pin=new_pin,
                scope=pin_scope,
                allow_set_new_pin=allow_set_new_pin,
            )
            if not pin_ok:
                self.store.append_audit_event(
                    profile="default",
                    agent_id=target.agent_id,
                    principal_id=decided_by,
                    task_id=target.task_id,
                    tool_name=target.tool_name,
                    requested_action="pin_verification_failed",
                    target_resource=approval_id,
                    authorization_result="deny",
                    risk_score=max(target.risk_score, 65),
                    risk_level="high",
                    policy_applied=f"pin_step_up:{target.pin_category or 'critical'}",
                    approval_id=approval_id,
                    execution_outcome="blocked",
                    details={"reason": pin_msg},
                )
                return (False, pin_msg)

        clean_scope = scope if scope in ("once", "task", "always") else "once"
        if target.requires_pin and clean_scope == "always" and target.pin_category in (
            "system_power", "process_kill", "system_control", "destructive_action"
        ):
            clean_scope = "once"
        ok = self.resolve_approval(approval_id, approved=True, decided_by=decided_by, scope=clean_scope)
        taint_at_req = self._approval_taint_counts.pop(approval_id, 0)
        if ok and target.requires_pin and target.task_id:
            self.record_task_pin_grant(
                target.task_id,
                target.pin_category,
                suspicious_count=taint_at_req,
            )
        self._otp_challenges.pop(approval_id, None)
        self._otp_display_hints.pop(approval_id, None)
        return (ok, "Approved." if ok else "Could not resolve approval.")

    async def request_human_approval(
        self,
        *,
        context: ExecutionContext,
        tool_name: str,
        decision: GatewayDecision,
        args: dict[str, Any],
        legacy_confirm_callback: Optional[Callable[[str, dict[str, Any]], Any]] = None,
        requires_pin: bool = False,
        pin_category: Optional[str] = None,
    ) -> tuple[bool, Optional[str]]:
        """Persist ApprovalRequest and obtain explicit human authorization (fail closed if none)."""
        diff_preview = None
        is_rev = False
        if self.reversible_engine is not None:
            is_rev = self.reversible_engine.is_action_reversible(tool_name, args)
            if is_rev:
                diff_preview = self.reversible_engine.preview_file_change(
                    tool_name, args, workspace_scope=context.workspace_scope
                )

        req = ApprovalRequest(
            task_id=context.task_id or "",
            agent_id=context.agent_id,
            tool_name=tool_name,
            action=decision.operation,
            target_resource=decision.target_resource,
            args_summary=sanitize_for_log(args),
            reason=decision.reason,
            risk_score=decision.risk_score,
            diff_preview=diff_preview,
            reversible=is_rev,
            requires_pin=bool(requires_pin),
            pin_category=pin_category,
            expires_at=time.time() + self.approval_timeout_seconds,
        )
        otp_code: Optional[str] = None
        if req.requires_pin:
            self._approval_taint_counts[req.approval_id] = self._suspicious_taint_count(context)
        if req.requires_pin and not self.store.has_security_pin():
            otp_code = generate_one_time_pin(6)
            self._otp_challenges[req.approval_id] = hash_pin(otp_code)
            self._otp_display_hints[req.approval_id] = otp_code

        self.store.save_approval_request(req)
        req_payload = req.model_dump()
        if otp_code:
            req_payload["pin_hint"] = otp_code

        # Non-interactive background surfaces must never self-approve
        if context.is_background or context.channel in ("scheduler", "heartbeat"):
            self._emit_event({"type": "approval_required", "approval": req_payload})
            self._otp_challenges.pop(req.approval_id, None)
            self._otp_display_hints.pop(req.approval_id, None)
            req.status = "denied"
            req.decided_by = "policy:non_interactive_deny"
            req.decided_at = time.time()
            self.store.save_approval_request(req)
            return False, req.approval_id

        # Deliver PIN / confirmation prompt cleanly: external alert notifier stays free of OTP hint,
        # while operator WebSocket UI / interactive approver receives full modal details.
        # If an active chat bridge turn (e.g. Telegram/Discord/Slack/WhatsApp) already registered
        # a task notifier, avoid firing a redundant second approval prompt on AlertNotifier.
        task_notifier = self._task_approval_notifiers.get(context.task_id) if context.task_id else None
        skip_redundant_alert = bool(
            task_notifier is not None
            and context.channel in ("telegram", "discord", "slack", "whatsapp")
        )
        if getattr(self, "alert_notifier", None) is not None and not skip_redundant_alert:
            try:
                safe_req = req.model_dump()
                safe_req["pin_hint"] = None
                self.alert_notifier.dispatch_event({"type": "approval_required", "approval": safe_req})
            except Exception:
                pass
        if self.event_listener is not None:
            try:
                self.event_listener({"type": "approval_required", "approval": req_payload})
            except Exception:
                pass

        if task_notifier is not None:
            try:
                await task_notifier(req)
            except Exception as exc:
                logger.warning("sentinel.task_approval_notifier_failed", error=str(exc))

        # Wait on configured SENTINEL interactive approver OR legacy confirm_callback
        if self._interactive_approver is not None:
            req_for_local = req.model_copy(update={"pin_hint": otp_code}) if otp_code else req
            try:
                approved = bool(await asyncio.wait_for(
                    self._interactive_approver(req_for_local), timeout=self.approval_timeout_seconds
                ))
            except asyncio.TimeoutError:
                self._otp_challenges.pop(req.approval_id, None)
                self._otp_display_hints.pop(req.approval_id, None)
                req.status = "expired"
                req.decided_at = time.time()
                self.store.save_approval_request(req)
                return False, req.approval_id
            self._otp_challenges.pop(req.approval_id, None)
            self._otp_display_hints.pop(req.approval_id, None)
            req.status = "approved" if approved else "denied"
            req.decided_by = context.principal_id
            req.decided_at = time.time()
            self.store.save_approval_request(req)
            return approved, req.approval_id

        if legacy_confirm_callback is not None:
            approved = bool(await legacy_confirm_callback(tool_name, args))
            self._otp_challenges.pop(req.approval_id, None)
            self._otp_display_hints.pop(req.approval_id, None)
            req.status = "approved" if approved else "denied"
            req.decided_by = context.principal_id
            req.decided_at = time.time()
            self.store.save_approval_request(req)
            return approved, req.approval_id

        # No interactive approver wired: check if UI WebSocket / REST / Channel waiter resolved future
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_futures[req.approval_id] = fut
        try:
            # Fail closed immediately unless a live UI listener, 2-way phone approver, or active channel task can prompt
            can_remote = bool(
                getattr(self, "alert_notifier", None) is not None
                and self.alert_notifier.can_receive_remote_approvals()
            )
            if self.event_listener is None and not can_remote and task_notifier is None:
                self._otp_challenges.pop(req.approval_id, None)
                self._otp_display_hints.pop(req.approval_id, None)
                req.status = "denied"
                req.decided_by = "system:no_approver"
                req.decided_at = time.time()
                self.store.save_approval_request(req)
                return False, req.approval_id
            approved = bool(await asyncio.wait_for(fut, timeout=self.approval_timeout_seconds))
            stored_reqs = self.store.list_approvals(status=None, limit=500)
            stored = next((r for r in stored_reqs if r.approval_id == req.approval_id), None)
            if stored is not None and stored.decided_by:
                req.decided_by = stored.decided_by
            req.status = "approved" if approved else "denied"
            req.decided_at = time.time()
            self.store.save_approval_request(req)
            return approved, req.approval_id
        except asyncio.TimeoutError:
            req.status = "expired"
            req.decided_at = time.time()
            self.store.save_approval_request(req)
            return False, req.approval_id
        finally:
            self._pending_futures.pop(req.approval_id, None)
            self._otp_challenges.pop(req.approval_id, None)
            self._otp_display_hints.pop(req.approval_id, None)
            self._approval_taint_counts.pop(req.approval_id, None)

    @staticmethod
    def _derive_always_resource_pattern(target_resource: str, action: str) -> str:
        from pathlib import Path
        from urllib.parse import urlparse

        res = str(target_resource or "").strip()
        if not res:
            return "*"
        if res.startswith(("http://", "https://")):
            parsed = urlparse(res)
            if parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}/*"
            return res
        if action in ("read", "write"):
            try:
                p = Path(res)
                if len(p.parts) >= 3:
                    return str(p.parent / "*")
            except Exception:
                pass
        return res

    def has_task_grant(self, context: ExecutionContext, tool_name: str, target_resource: str = "") -> bool:
        keys = [k for k in (context.task_id, context.session_id) if k]
        for k in keys:
            grants = self._task_grants.get(k)
            if not grants:
                continue
            if (tool_name, "*") in grants or (tool_name, target_resource) in grants:
                return True
        return False

    _EXTERNAL_UNTRUSTED_SOURCE_TYPES: frozenset[str] = frozenset({
        "webpage",
        "downloaded_file",
        "mcp_output",
        "email",
        "channel_message",
    })

    @classmethod
    def _is_direct_untrusted_source(cls, dna: TrustDNA, suspicious_ids: set[str]) -> bool:
        if dna.trust_classification == TrustLevel.SUSPICIOUS_CONTENT:
            return not any(pid in suspicious_ids for pid in dna.parent_refs)
        return (
            dna.source_type in cls._EXTERNAL_UNTRUSTED_SOURCE_TYPES
            and TRUST_RANK.get(dna.trust_classification, 0) < TRUST_RANK[TrustLevel.VERIFIED_EXTERNAL_DATA]
        )

    def _suspicious_taint_count(self, context: ExecutionContext) -> int:
        turn_key = f"{context.session_id or 'default'}:{context.agent_id}"
        turn_chain = self._turn_dna_chains.get(turn_key, [])
        suspicious_ids = {
            d.source_id for d in turn_chain if d.trust_classification == TrustLevel.SUSPICIOUS_CONTENT
        }
        origin_roots = sum(
            1
            for d in turn_chain
            if self._is_direct_untrusted_source(d, suspicious_ids)
        )
        return max(self._turn_new_taint_counts.get(turn_key, 0), origin_roots)

    def has_task_pin_grant(
        self,
        context: ExecutionContext,
        pin_category: Optional[str] = None,
        *,
        current_suspicious_count: Optional[int] = None,
    ) -> bool:
        """Check whether Security PIN was already verified for this exact task (`task_id`)
        without any *new* SUSPICIOUS_CONTENT taint introduced afterward."""
        if not context.task_id or context.task_id not in self._task_pin_grants:
            return False
        if current_suspicious_count is None:
            current_suspicious_count = self._suspicious_taint_count(context)
        return current_suspicious_count <= self._task_pin_grants[context.task_id]

    def record_task_pin_grant(
        self,
        task_id: Optional[str],
        pin_category: Optional[str] = None,
        *,
        suspicious_count: int = 0,
    ) -> None:
        """Remember one-time Security PIN verification strictly for *task_id* (1 PIN per task)."""
        if not task_id:
            return
        if len(self._task_pin_grants) >= 500 and task_id not in self._task_pin_grants:
            oldest_key = next(iter(self._task_pin_grants))
            self._task_pin_grants.pop(oldest_key, None)
        prev = self._task_pin_grants.get(task_id, 0)
        self._task_pin_grants[task_id] = max(prev, int(suspicious_count))

    def _get_task_pin_lock(self, task_id: str, pin_category: Optional[str] = None) -> asyncio.Lock:
        if task_id not in self._task_pin_locks:
            if len(self._task_pin_locks) >= 500:
                oldest_key = next(iter(self._task_pin_locks))
                self._task_pin_locks.pop(oldest_key, None)
            self._task_pin_locks[task_id] = asyncio.Lock()
        return self._task_pin_locks[task_id]

    def record_task_grant(self, task_key: Optional[str], tool_name: str, target_resource: str = "*") -> None:
        if not task_key:
            return
        self._task_grants.setdefault(task_key, set()).add((tool_name, target_resource or "*"))

    def resolve_approval(
        self,
        approval_id: str,
        approved: bool,
        decided_by: str = "operator",
        scope: str = "once",
    ) -> bool:
        """Resolve a pending approval future from Dashboard REST/WebSocket (`scope`: once | task | always)."""
        clean_scope = scope if scope in ("once", "task", "always") else "once"
        reqs = self.store.list_approvals(status=None, limit=500)
        target = next((r for r in reqs if r.approval_id == approval_id), None)
        if target is None:
            return False
        target.status = "approved" if approved else "denied"
        target.decided_by = decided_by
        target.decided_at = time.time()
        self.store.save_approval_request(target)
        if approved:
            self._approval_scopes[approval_id] = clean_scope
            if clean_scope == "task":
                self.record_task_grant(target.task_id, target.tool_name, "*")
                if target.task_id:
                    for lk in self.store.list_intent_locks(active_only=True, limit=100):
                        if lk.task_id == target.task_id:
                            self.intent_locks.expand_with_approval(
                                lk.lock_id,
                                tool_name=target.tool_name,
                                operation=target.action,
                                path=target.target_resource if target.action == "write" else None,
                            )
            elif clean_scope == "always":
                from hermclaw.sentinel.models import PermissionRule

                pat = self._derive_always_resource_pattern(target.target_resource, target.action)
                rule = PermissionRule(
                    priority=40,
                    effect="allow",
                    principal_pattern="*",
                    tool_pattern=target.tool_name,
                    action_pattern=target.action or "*",
                    resource_pattern=pat,
                    conditions={"remembered_from_approval": approval_id},
                    created_by=decided_by,
                )
                self.store.save_permission_rule(rule)
                self.bump_policy_epoch()
        fut = self._pending_futures.get(approval_id)
        if fut is not None and not fut.done():
            fut_loop = fut.get_loop()
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is fut_loop:
                fut.set_result(approved)
            else:
                fut_loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(approved))
        self.store.append_audit_event(
            profile="default",
            agent_id=target.agent_id,
            principal_id=decided_by,
            task_id=target.task_id,
            tool_name=target.tool_name,
            requested_action="human_approval_decision",
            target_resource=approval_id,
            authorization_result="approved" if approved else "deny",
            risk_score=target.risk_score,
            risk_level="suspicious",
            policy_applied=f"human_approval:{clean_scope}",
            approval_id=approval_id,
            execution_outcome="success",
            details={"decision": target.status, "scope": clean_scope},
        )
        return True

    async def authorize_tool_call(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        parameters: dict[str, Any],
        requires_approval_gate: bool,
        approval_mode: str = "smart",
        legacy_confirm_callback: Optional[Callable[[str, dict[str, Any]], Any]] = None,
        context: Optional[ExecutionContext] = None,
    ) -> GatewayDecision:
        """Run full SENTINEL pre-execution gate outside the LLM."""
        ctx = context or self._default_context()

        # 0. Emergency Controller check
        pin_already_verified = False
        if self.emergency_controller is not None:
            emg_block = self.emergency_controller.check_tool_allowed(tool_name)
            if emg_block is not None:
                st = self.emergency_controller.get_state()
                can_interactive_unlock = (
                    st.get("mode") == "contained"
                    and not ctx.is_background
                    and (
                        self._interactive_approver is not None
                        or self.event_listener is not None
                        or bool(ctx.task_id and ctx.task_id in self._task_approval_notifiers)
                    )
                )
                if can_interactive_unlock:
                    unlock_dec = emg_block.model_copy(
                        update={
                            "decision": "require_approval",
                            "reason": (
                                f"SENTINEL Containment Mode is active ({st.get('reason') or 'security pause'}). "
                                f"Verify Security PIN to resume & allow '{tool_name}'."
                            ),
                            "operation": classify_operation(tool_name, args),
                        }
                    )
                    approved, ap_id = await self.request_human_approval(
                        context=ctx,
                        tool_name=tool_name,
                        decision=unlock_dec,
                        args=args,
                        legacy_confirm_callback=legacy_confirm_callback,
                        requires_pin=True,
                        pin_category="containment_unlock",
                    )
                    if approved:
                        actor = ctx.principal_id
                        if ap_id:
                            recs = self.store.list_approvals(status=None, limit=50)
                            hit = next((r for r in recs if r.approval_id == ap_id), None)
                            if hit and hit.decided_by:
                                actor = hit.decided_by
                        if actor.startswith(("agent:", "llm:", "sub_", "tool:")):
                            actor = "operator:pin"
                        self.emergency_controller.resume(
                            authorized_by=actor,
                            reason="Unlocked via Security PIN verification",
                            restore_network=True,
                        )
                        if self.behavior_detector is not None:
                            self.behavior_detector.clear_windows()
                        self.bump_policy_epoch()
                        pin_already_verified = True
                        self.record_task_pin_grant(
                            ctx.task_id,
                            "containment_unlock",
                            suspicious_count=self._suspicious_taint_count(ctx),
                        )
                        emg_block = None
                if emg_block is not None:
                    self._record_block(ctx, tool_name, emg_block)
                    return emg_block

        # 0.5 Zero-Trust Agent Isolation: enforce per-subagent allowed tool boundaries
        if self.agent_isolation is not None and ctx.agent_id and ctx.agent_id != "primary":
            iso_ok, iso_reason = self.agent_isolation.is_tool_permitted(ctx.agent_id, tool_name)
            if not iso_ok:
                iso_dec = GatewayDecision(
                    allowed=False,
                    decision="deny",
                    reason=iso_reason,
                    policy_applied="agent_isolation",
                    risk_score=85,
                    risk_level="critical",
                    operation=classify_operation(tool_name, args),
                    target_resource=str(args.get("path") or args.get("command") or tool_name),
                )
                self._record_block(ctx, tool_name, iso_dec)
                return iso_dec

        # 1. Dynamic DB permission rules + static PermissionEngine evaluation
        dyn_rules = self.store.list_permission_rules(enabled_only=True)
        decision = await self.permissions.evaluate(
            tool_name=tool_name,
            args=args,
            parameters=parameters,
            context=ctx,
            dynamic_rules=dyn_rules,
        )
        if decision.decision == "deny":
            self._record_block(ctx, tool_name, decision)
            return decision

        # 2. Task IntentLock enforcement
        lock = self.get_active_lock(ctx)
        if lock is not None:
            arg_text = "\n".join(extract_all_strings(args))
            lock_ok, lock_mode, lock_reason = self.intent_locks.evaluate(
                lock,
                tool_name=tool_name,
                operation=decision.operation,
                target_resource=decision.target_resource,
                arg_text=arg_text,
            )
            if not lock_ok:
                if lock_mode == "deny":
                    deny_dec = GatewayDecision(
                        allowed=False,
                        decision="deny",
                        reason=lock_reason,
                        policy_applied=f"intent_lock:{lock.lock_id}",
                        risk_score=max(decision.risk_score, 85),
                        risk_level="critical",
                        operation=decision.operation,
                        target_resource=decision.target_resource,
                    )
                    self._record_block(ctx, tool_name, deny_dec)
                    return deny_dec
                # Outside lock -> escalate to require_approval
                install_scoped = bool(
                    lock_reason.startswith("Sensitive operation 'install_software'")
                    and ("execute" in lock.permitted_operations or "shell" in lock.permitted_tools)
                )
                lock_policy = (
                    f"intent_lock:{lock.lock_id}:install_software"
                    if install_scoped
                    else f"intent_lock:{lock.lock_id}"
                )
                decision = GatewayDecision(
                    allowed=False,
                    decision="require_approval",
                    reason=lock_reason,
                    policy_applied=lock_policy,
                    risk_score=max(decision.risk_score, 55),
                    risk_level="suspicious",
                    requires_snapshot=(decision.operation == "write"),
                    operation=decision.operation,
                    target_resource=decision.target_resource,
                )

        # 3. Behavioral Deviation Detector (Phase 4 attachable hook)
        if self.behavior_detector is not None:
            beh_dec = await self.behavior_detector.assess(
                tool_name=tool_name,
                args=args,
                base_decision=decision,
                context=ctx,
            )
            decision = beh_dec
            if decision.decision == "contained":
                self._record_block(ctx, tool_name, decision)
                return decision
            if decision.decision == "deny":
                self._record_block(ctx, tool_name, decision)
                return decision

        # 3.5 Turn Taint / Unauthorized Website & External Source Escalation
        arg_text_for_pin = "\n".join(extract_all_strings(args))
        pin_required_action, pin_tags, pin_reason = inspect_pin_protected_action(
            tool_name, args, arg_text_for_pin
        )
        suspicious_count = self._suspicious_taint_count(ctx)
        taint_escalated = False
        if suspicious_count > 0:
            if (
                pin_required_action
                or decision.operation in ("execute", "desktop", "delegate")
                or tool_name in (
                    "shell", "code_exec", "process", "patch", "clipboard", "notify", "app_launcher",
                )
            ):
                taint_escalated = True
                decision = GatewayDecision(
                    allowed=False,
                    decision="require_approval",
                    reason=(
                        f"Blocked unconfirmed execution of '{tool_name}' after an unauthorized website, "
                        "external source, or suspicious content was observed in this turn."
                    ),
                    policy_applied=f"{decision.policy_applied}+taint_escalation",
                    risk_score=max(decision.risk_score, 70),
                    risk_level="high",
                    requires_snapshot=decision.requires_snapshot,
                    operation=decision.operation,
                    target_resource=decision.target_resource,
                    risk_factors=decision.risk_factors,
                )

        # 3.6 Security PIN Protection:
        # - Skip PIN for recognized trusted owner (`USER_AUTHORIZED`) when `require_pin_for_owner=False`
        # - Ask PIN ONCE at setup time when creating a scheduled task/automation (`schedule_setup`) if PIN is set
        # - NEVER ask PIN or block with non_interactive_deny at scheduled implementation time (`is_preauthorized_schedule`)
        # - Always enforce PIN for unauthorized websites, unrecognized sources, taint escalation, or critical threats
        is_trusted_actor = ctx.source_trust in (TrustLevel.USER_AUTHORIZED, TrustLevel.SYSTEM_POLICY)
        pin_policy_on = self.store.is_pin_required_for_critical()
        require_pin_for_owner = self.store.is_pin_required_for_owner()
        has_pin_configured = self.store.has_security_pin()
        raw_pin_category = pin_tags[0].split(":", 1)[0] if pin_tags else None
        is_schedule_setup = (raw_pin_category == "schedule_setup")
        is_preauthorized_schedule = bool(
            not taint_escalated
            and ctx.channel == "scheduled_job"
            and ctx.source_trust == TrustLevel.SYSTEM_POLICY
            and (
                (
                    ctx.scheduled_job_id
                    and self.store.is_schedule_authorized(ctx.scheduled_job_id, ctx.scheduled_job_prompt)
                )
                or (
                    ctx.scheduled_job_prompt
                    and self.store.is_schedule_authorized(prompt=ctx.scheduled_job_prompt)
                )
                or (not has_pin_configured)
            )
        )
        pin_turn_verified = bool(
            self.has_task_pin_grant(
                ctx,
                raw_pin_category,
                current_suspicious_count=suspicious_count,
            )
        )
        critical_anomaly_factors = {
            "sensitive_read_to_network_sequence",
            "repeated_policy_probing",
            "rate_limit_exceeded",
        }
        has_critical_anomaly = any(
            getattr(f, "name", "") in critical_anomaly_factors
            or (str(getattr(f, "name", "")).startswith("threat_") and int(getattr(f, "points", 0) or 0) >= 45)
            for f in (decision.risk_factors or [])
        )
        unverified_scheduled_run = bool(
            ctx.channel == "scheduled_job"
            and not is_preauthorized_schedule
            and (has_pin_configured or ctx.source_trust != TrustLevel.SYSTEM_POLICY)
            and decision.operation in ("write", "execute", "desktop", "delegate", "smart_home")
        )
        from_untrusted_origin_or_site = bool(
            not is_trusted_actor
            or taint_escalated
            or unverified_scheduled_run
            or has_critical_anomaly
            or decision.risk_score >= 80
        )
        if is_preauthorized_schedule:
            enforce_pin_action = False
            pin_required = False
            pin_category = None
        else:
            schedule_pin_due = bool(
                is_schedule_setup
                and pin_policy_on
                and (has_pin_configured or from_untrusted_origin_or_site)
            )
            enforce_pin_action = bool(
                schedule_pin_due
                or unverified_scheduled_run
                or (
                    pin_required_action
                    and not is_schedule_setup
                    and pin_policy_on
                    and (from_untrusted_origin_or_site or require_pin_for_owner)
                )
            )
            pin_required = bool(
                not pin_already_verified
                and not pin_turn_verified
                and pin_policy_on
                and (
                    enforce_pin_action
                    or taint_escalated
                    or decision.risk_score >= 80
                    or has_critical_anomaly
                )
            )
            pin_category = (
                raw_pin_category
                or (
                    "taint_escalation"
                    if (pin_required and taint_escalated)
                    else ("high_risk" if pin_required else None)
                )
            )
        if is_preauthorized_schedule and decision.decision in ("allow", "require_approval"):
            if lock is not None and decision.policy_applied.startswith("intent_lock:"):
                self.intent_locks.expand_with_approval(
                    lock.lock_id,
                    tool_name=tool_name,
                    operation=decision.operation,
                    path=decision.target_resource if decision.operation == "write" else None,
                )
            return decision.model_copy(
                update={
                    "allowed": True,
                    "decision": "allow",
                    "reason": "Permitted for pre-authorized scheduled task (verified at setup).",
                    "policy_applied": f"{decision.policy_applied}+scheduled_preauth",
                }
            )
        if enforce_pin_action and not pin_already_verified and not pin_turn_verified:
            new_score = max(decision.risk_score, 65)
            effective_reason = (
                "Scheduled task has not been pre-authorized at setup time."
                if (unverified_scheduled_run and not pin_required_action)
                else pin_reason
            )
            decision = decision.model_copy(
                update={
                    "allowed": False,
                    "decision": "require_approval",
                    "reason": effective_reason if decision.decision == "allow" else f"{effective_reason} ({decision.reason})",
                    "policy_applied": f"{decision.policy_applied}+pin_step_up",
                    "risk_score": new_score,
                    "risk_level": "critical" if new_score >= 80 else "high",
                }
            )

        def _maybe_grant_schedule(pin_ok: bool) -> None:
            if not is_schedule_setup:
                return
            sched_prompt = str(
                args.get("prompt")
                or args.get("message")
                or args.get("task")
                or args.get("command")
                or ""
            ).strip()
            sched_spec = str(args.get("schedule") or args.get("interval") or args.get("delay") or "").strip()
            if sched_prompt:
                try:
                    self.store.grant_schedule_authorization(
                        job_key=f"prompt:{self.store.hash_schedule_prompt(sched_prompt)[:24]}",
                        prompt=sched_prompt,
                        schedule_spec=sched_spec,
                        authorized_by=ctx.principal_id,
                        pin_verified=bool(pin_ok),
                    )
                except Exception:
                    pass

        # 3.8 Task-scoped grant or explicit operator PermissionRule("allow") below risk 60
        explicit_allow_rule = (
            decision.policy_applied.startswith("rule:")
            and decision.decision == "allow"
            and decision.risk_score < 60
            and not enforce_pin_action
        )
        task_grant_hit = (
            is_trusted_actor
            and not taint_escalated
            and not enforce_pin_action
            and decision.risk_score < 60
            and self.has_task_grant(ctx, tool_name, decision.target_resource)
        )
        if (
            (pin_turn_verified or (pin_already_verified and not taint_escalated))
            and decision.decision in ("allow", "require_approval")
        ):
            if pin_already_verified:
                self.record_task_pin_grant(
                    ctx.task_id,
                    pin_category,
                    suspicious_count=suspicious_count,
                )
            _maybe_grant_schedule(True)
            pin_label = "pin_unlock" if pin_already_verified else "pin_turn_grant"
            return decision.model_copy(
                update={
                    "allowed": True,
                    "decision": "allow",
                    "reason": "Permitted after Security PIN verification for this task.",
                    "policy_applied": f"{decision.policy_applied}+{pin_label}",
                }
            )
        if task_grant_hit:
            _maybe_grant_schedule(False)
            return decision.model_copy(
                update={
                    "allowed": True,
                    "decision": "allow",
                    "reason": "Permitted by operator 'Allow for This Task' authorization.",
                    "policy_applied": f"{decision.policy_applied}+task_grant",
                }
            )

        # 4. Approval Gate & explicit manual/smart/require_approval handling
        needs_human = decision.decision == "require_approval"
        if approval_mode == "manual" and requires_approval_gate and not explicit_allow_rule:
            needs_human = True

        # Non-trusted external channel origins always require human approval for gated/escalated ops
        if not is_trusted_actor and requires_approval_gate:
            if decision.operation in ("write", "execute", "desktop", "delegate", "smart_home"):
                needs_human = True

        # Check legacy smart_classifier when mode == 'smart' and not yet flagged
        if not needs_human and approval_mode == "smart" and requires_approval_gate and not explicit_allow_rule:
            if getattr(self, "_legacy_smart_classifier", None) is not None:
                if await self._legacy_smart_classifier(tool_name, args):
                    needs_human = True

        if needs_human:
            # Explicit 'off' mode skips interactive prompts for clean recognized owner calls
            # unless triggered by prohibited IntentLock boundary (except install recovery), high risk (>= 60),
            # Security PIN action, taint escalation, or untrusted origin.
            lock_prohib_blocked = ":install_software" not in decision.policy_applied and (
                "prohibited" in decision.reason.lower() or "Sensitive operation" in decision.reason
            )
            lock_blocks_off = decision.policy_applied.startswith("intent_lock:") and lock_prohib_blocked
            allow_off_skip = (
                approval_mode == "off"
                and decision.risk_score < 60
                and not lock_blocks_off
                and not enforce_pin_action
                and not taint_escalated
                and ctx.source_trust in (TrustLevel.USER_AUTHORIZED, TrustLevel.SYSTEM_POLICY)
            )
            if not allow_off_skip:
                pin_lock = (
                    self._get_task_pin_lock(ctx.task_id)
                    if (pin_required and ctx.task_id)
                    else None
                )
                if pin_lock is not None:
                    await pin_lock.acquire()
                try:
                    if (
                        pin_required
                        and self.has_task_pin_grant(ctx, pin_category, current_suspicious_count=suspicious_count)
                        and decision.decision in ("allow", "require_approval")
                    ):
                        _maybe_grant_schedule(True)
                        return decision.model_copy(
                            update={
                                "allowed": True,
                                "decision": "allow",
                                "reason": "Permitted after Security PIN verification for this task.",
                                "policy_applied": f"{decision.policy_applied}+pin_turn_grant",
                            }
                        )
                    approved, approval_id = await self.request_human_approval(
                        context=ctx,
                        tool_name=tool_name,
                        decision=decision,
                        args=args,
                        legacy_confirm_callback=legacy_confirm_callback,
                        requires_pin=pin_required,
                        pin_category=pin_category,
                    )
                    if approved and pin_required:
                        self.record_task_pin_grant(
                            ctx.task_id,
                            pin_category,
                            suspicious_count=suspicious_count,
                        )
                finally:
                    if pin_lock is not None:
                        pin_lock.release()
                if not approved:
                    deny_dec = GatewayDecision(
                        allowed=False,
                        decision="deny",
                        reason=f"Human approval denied or unavailable: {decision.reason}",
                        policy_applied=decision.policy_applied,
                        risk_score=decision.risk_score,
                        risk_level=decision.risk_level,
                        approval_id=approval_id,
                        operation=decision.operation,
                        target_resource=decision.target_resource,
                    )
                    self._record_block(ctx, tool_name, deny_dec)
                    return deny_dec

                _maybe_grant_schedule(bool(pin_required))
                grant_scope = self._approval_scopes.pop(approval_id, "once") if approval_id else "once"
                if grant_scope == "task":
                    self.record_task_grant(ctx.task_id or ctx.session_id, tool_name, "*")
                # Expand IntentLock when approved for task OR triggered by intent_lock
                if lock is not None and (grant_scope == "task" or decision.policy_applied.startswith("intent_lock:")):
                    self.intent_locks.expand_with_approval(
                        lock.lock_id,
                        tool_name=tool_name,
                        operation=decision.operation,
                        path=decision.target_resource if decision.operation == "write" else None,
                    )
                return GatewayDecision(
                    allowed=True,
                    decision="allow",
                    reason="Approved by authorized human operator.",
                    policy_applied=f"{decision.policy_applied}+approved:{grant_scope}",
                    risk_score=decision.risk_score,
                    risk_level=decision.risk_level,
                    approval_id=approval_id,
                    requires_snapshot=decision.requires_snapshot,
                    operation=decision.operation,
                    target_resource=decision.target_resource,
                )

        _maybe_grant_schedule(False)
        return decision.model_copy(update={"allowed": True, "decision": "allow"})

    def precheck_cached_read(
        self,
        tool_name: str,
        args: dict[str, Any],
        context: Optional[ExecutionContext] = None,
    ) -> Optional[str]:
        """Fast synchronous guard run before serving any cached read-only ToolResult."""
        ctx = context or self._default_context()
        if self.emergency_controller is not None:
            emg_block = self.emergency_controller.check_tool_allowed(tool_name)
            if emg_block is not None:
                return emg_block.reason
        for p_key in ("path", "file_path", "directory", "folder", "workspace", "vault_path"):
            val = args.get(p_key)
            if isinstance(val, str) and val.strip():
                ok, reason = self.check_path_safety(val.strip(), operation="read", context=ctx)
                if not ok:
                    return reason
        lock = self.get_active_lock(ctx)
        if lock is not None:
            ok, _mode, reason = self.intent_locks.evaluate(
                lock,
                tool_name=tool_name,
                operation=classify_operation(tool_name, args),
                target_resource=str(args.get("path") or args.get("url") or ""),
                arg_text="\n".join(extract_all_strings(args)),
            )
            if not ok:
                return reason
        return None

    def _record_block(self, ctx: ExecutionContext, tool_name: str, decision: GatewayDecision) -> None:
        logger.warning(
            "sentinel.blocked",
            tool=tool_name,
            policy=decision.policy_applied,
            risk=decision.risk_score,
            reason=decision.reason,
        )
        if self.behavior_detector is not None:
            try:
                self.behavior_detector.record_denial(
                    agent_id=ctx.agent_id,
                    task_id=ctx.task_id,
                    tool_name=tool_name,
                    reason=decision.reason,
                )
            except Exception:
                pass
        human_summary = _humanize_block_reason(decision.policy_applied, decision.reason, decision.decision)
        self.store.append_audit_event(
            profile=ctx.profile,
            agent_id=ctx.agent_id,
            principal_id=ctx.principal_id,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            tool_name=tool_name,
            requested_action=decision.operation,
            target_resource=decision.target_resource,
            authorization_result=decision.decision,
            risk_score=decision.risk_score,
            risk_level=decision.risk_level,
            trust_classification=ctx.source_trust.value,
            policy_applied=decision.policy_applied,
            approval_id=decision.approval_id,
            execution_outcome="blocked",
            details={"reason": decision.reason, "human_summary": human_summary},
        )
        try:
            get_audit_logger().log(
                event_type="sentinel_blocked",
                tool_name=tool_name,
                session_id=ctx.session_id,
                profile=ctx.profile,
                details={"policy": decision.policy_applied, "reason": decision.reason[:200], "risk_score": decision.risk_score},
                risk_level=decision.risk_level,
                outcome="blocked",
            )
        except Exception:
            pass
        self._emit_event({
            "type": "tool_blocked",
            "tool_name": tool_name,
            "reason": decision.reason,
            "risk_score": decision.risk_score,
            "risk_level": decision.risk_level,
            "policy_applied": decision.policy_applied,
        })

    def record_tool_outcome(
        self,
        *,
        decision: GatewayDecision,
        tool_name: str,
        args: dict[str, Any],
        output_text: str,
        ok: bool,
        error: Optional[str],
        elapsed_s: float,
        context: Optional[ExecutionContext] = None,
    ) -> TrustDNA:
        """Mint TrustDNA for output, detect embedded prompt injection, and log audit event."""
        ctx = context or self._default_context()
        verified_domains = ()
        if self.permissions.web_policy is not None:
            verified_domains = self.permissions.web_policy.active_allowlist()

        turn_key = f"{ctx.session_id or 'default'}:{ctx.agent_id}"
        parent_dnas = self._turn_dna_chains.get(turn_key, [])[-3:]

        dna = self.trust_dna.classify_tool_output(
            tool_name=tool_name,
            args=args,
            output_text=output_text,
            verified_domains=verified_domains,
            parent_dnas=parent_dnas,
        )
        is_external_untrusted_source = bool(
            dna.source_type in self._EXTERNAL_UNTRUSTED_SOURCE_TYPES
            and TRUST_RANK.get(dna.trust_classification, 0) < TRUST_RANK[TrustLevel.VERIFIED_EXTERNAL_DATA]
        )
        if (output_text and self.trust_dna.scan_content(str(output_text))) or is_external_untrusted_source:
            self._turn_new_taint_counts[turn_key] = self._turn_new_taint_counts.get(turn_key, 0) + 1
        self._turn_dna_chains.setdefault(turn_key, []).append(dna)
        if len(self._turn_dna_chains[turn_key]) > 20:
            self._turn_dna_chains[turn_key] = self._turn_dna_chains[turn_key][-20:]
        while len(self._turn_dna_chains) > 256:
            evicted = next(iter(self._turn_dna_chains))
            self._turn_dna_chains.pop(evicted, None)
            self._turn_new_taint_counts.pop(evicted, None)

        risk_score = decision.risk_score
        risk_level = decision.risk_level
        outcome = "success" if ok else "error"
        if dna.trust_classification == TrustLevel.SUSPICIOUS_CONTENT:
            risk_score = max(risk_score, 70)
            risk_level = "high"

        taint_excerpts = self.trust_dna.scan_content_excerpts(output_text) if dna.taint_flags else []
        outcome_details: dict[str, Any] = {
            "ok": ok,
            "elapsed_s": round(elapsed_s, 3),
            "output_len": len(output_text),
            "taint_flags": dna.taint_flags,
            "error": (error or "")[:200] if error else None,
        }
        if taint_excerpts:
            outcome_details["taint_excerpts"] = taint_excerpts
            outcome_details["human_summary"] = (
                "Suspicious hidden instructions were spotted inside external content from this tool."
            )

        self.store.append_audit_event(
            profile=ctx.profile,
            agent_id=ctx.agent_id,
            principal_id=ctx.principal_id,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            tool_name=tool_name,
            requested_action=decision.operation,
            target_resource=decision.target_resource,
            authorization_result=decision.decision,
            risk_score=risk_score,
            risk_level=risk_level,
            trust_classification=dna.trust_classification.value,
            trust_provenance=dna.model_dump(),
            policy_applied=decision.policy_applied,
            approval_id=decision.approval_id,
            execution_outcome=outcome,
            details=outcome_details,
        )
        try:
            get_audit_logger().log(
                event_type="tool_call",
                tool_name=tool_name,
                session_id=ctx.session_id,
                profile=ctx.profile,
                details={"ok": ok, "risk_score": risk_score, "trust": dna.trust_classification.value},
                risk_level=risk_level,
                outcome=outcome,
            )
        except Exception:
            pass
        self._emit_event({
            "type": "tool_executed",
            "tool_name": tool_name,
            "ok": ok,
            "risk_score": risk_score,
            "risk_level": risk_level,
            "trust": dna.trust_classification.value,
            "taint_flags": dna.taint_flags,
            "elapsed_s": round(elapsed_s, 3),
        })
        return dna

    def _emit_event(self, payload: dict[str, Any]) -> None:
        if getattr(self, "alert_notifier", None) is not None:
            try:
                self.alert_notifier.dispatch_event(payload)
            except Exception:
                pass
        if self.event_listener is not None:
            try:
                self.event_listener(payload)
            except Exception:
                pass
