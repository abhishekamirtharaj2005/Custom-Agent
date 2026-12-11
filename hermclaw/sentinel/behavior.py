"""Behavioral Deviation Detector: deterministic + statistical anomaly risk scoring."""

from __future__ import annotations

import collections
import dataclasses
import re
import time
import uuid
from pathlib import Path
from typing import Any, Deque, Optional

import structlog

from hermclaw.security.audit import RateLimiter
from hermclaw.sentinel.models import ExecutionContext, GatewayDecision, RiskFactor, TrustLevel
from hermclaw.sentinel.permissions import extract_all_strings, is_protected_path
from hermclaw.sentinel.store import SentinelStore, sanitize_for_log

logger = structlog.get_logger(__name__)

_PURE_NETWORK_EXFIL_TOOLS = frozenset({
    "web_search", "url_read", "web_readability", "firecrawl_scrape",
    "browser", "browser_vision", "twitter_search",
})
_EXEC_EXFIL_TOOLS = frozenset({"shell", "code_exec", "process"})
_SENSITIVE_READS = frozenset({"file_read", "grep_search", "list_dir", "pdf_read", "system_info", "clipboard"})
_SENSITIVE_FILENAME_RE = re.compile(
    r"(^|[/\\])(\.env(\..*)?|.*?(secret|credential|password|passwd|id_rsa|id_ed25519|wallet|config_secret|token\.).*|user\.md|soul\.md|memory\.md)$",
    re.IGNORECASE,
)
_OUTBOUND_CMD_RE = re.compile(
    r"(https?://|\b(curl|wget|Invoke-WebRequest|iwr|Invoke-RestMethod|irm|nc|ncat|scp|ssh|ftp|requests\.|httpx\.|urllib|socket\.)\b)",
    re.IGNORECASE,
)


def _is_sensitive_read_target(target: str) -> bool:
    if not target:
        return False
    if is_protected_path(target)[0]:
        return True
    norm = str(target).strip().replace("\\", "/").lower()
    basename = Path(norm).name
    if basename.endswith((".pem", ".key", ".p12", ".pfx", ".kdbx")):
        return True
    return bool(_SENSITIVE_FILENAME_RE.search(norm))


@dataclasses.dataclass
class BehaviorThresholds:
    low_risk: int = 20
    suspicious: int = 40
    high_risk: int = 60
    critical: int = 80


@dataclasses.dataclass
class _WindowEvent:
    ts: float
    tool_name: str
    operation: str
    target_resource: str
    denied: bool
    read_sensitive: bool = False


class BehavioralDeviationDetector:
    """Monitors invocation sequences, rates, exfiltration chains, and anomalous bursts."""

    def __init__(
        self,
        store: SentinelStore,
        *,
        thresholds: Optional[BehaviorThresholds] = None,
        emergency_controller: Optional[Any] = None,
        rate_limiter: Optional[RateLimiter] = None,
    ) -> None:
        self._store = store
        self.thresholds = thresholds or BehaviorThresholds()
        self.emergency_controller = emergency_controller
        self._rate_limiter = rate_limiter or self._build_default_limiter()
        self._windows: dict[str, Deque[_WindowEvent]] = collections.defaultdict(
            lambda: collections.deque(maxlen=120)
        )
        self._tool_freq_baseline: dict[str, list[float]] = collections.defaultdict(list)
        self._denied_streak: dict[str, int] = collections.defaultdict(int)

    @staticmethod
    def _build_default_limiter() -> RateLimiter:
        rl = RateLimiter(default_rpm=120)
        rl.set_limit("shell", 45)
        rl.set_limit("code_exec", 45)
        rl.set_limit("process", 30)
        rl.set_limit("browser", 40)
        rl.set_limit("app_launcher", 25)
        rl.set_limit("delegate", 40)
        rl.set_limit("file_write", 80)
        return rl

    def clear_windows(self) -> None:
        """Reset sliding behavioral windows and denial streaks after operator resume."""
        self._windows.clear()
        self._denied_streak.clear()
        self._rate_limiter = self._build_default_limiter()

    def record_denial(self, *, agent_id: str, task_id: Optional[str], tool_name: str, reason: str) -> None:
        """Track consecutive/repeated denied calls so escalation probing raises risk."""
        key = f"{agent_id}:{task_id or 'default'}"
        self._denied_streak[key] += 1
        self._windows[key].append(
            _WindowEvent(
                ts=time.time(),
                tool_name=tool_name,
                operation="denied",
                target_resource=reason[:120],
                denied=True,
            )
        )

    def _window_key(self, context: ExecutionContext) -> str:
        return f"{context.agent_id}:{context.task_id or context.session_id or 'default'}"

    def _statistical_burst_zscore(self, wkey: str, now: float) -> float:
        """Measure call-rate Z-score over 30s recent window vs historical baseline."""
        hist = self._windows[wkey]
        recent_10s = sum(1 for ev in hist if (now - ev.ts) <= 10.0)
        baseline = self._tool_freq_baseline[wkey]
        baseline.append(float(recent_10s))
        if len(baseline) > 60:
            del baseline[: len(baseline) - 60]
        if len(baseline) < 6:
            return 0.0
        prior = baseline[:-1]
        mean = sum(prior) / len(prior)
        var = sum((x - mean) ** 2 for x in prior) / len(prior)
        std = var ** 0.5
        if std < 1.0:
            return max(0.0, (recent_10s - mean) / 2.0)
        return (recent_10s - mean) / std

    async def assess(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        base_decision: GatewayDecision,
        context: ExecutionContext,
    ) -> GatewayDecision:
        """Combine deterministic risk signals + sequence/statistical anomaly detection."""
        now = time.time()
        wkey = self._window_key(context)
        window = self._windows[wkey]
        score = int(base_decision.risk_score)
        factors = list(base_decision.risk_factors)
        op = base_decision.operation
        target = base_decision.target_resource

        # 1. Rate-limit check per tool
        rl_ok, rl_reason = self._rate_limiter.check(tool_name)
        if not rl_ok:
            score += 45
            factors.append(RiskFactor(name="rate_limit_exceeded", points=45, reason=rl_reason))

        # 2. Repeated blocked/probing attempts (permission escalation behavior)
        denials_recent = sum(1 for ev in window if ev.denied and (now - ev.ts) <= 120.0)
        if denials_recent >= 3:
            pts = min(50, denials_recent * 15)
            score += pts
            factors.append(
                RiskFactor(
                    name="repeated_policy_probing",
                    points=pts,
                    reason=f"{denials_recent} denied tool attempts detected within 120s.",
                )
            )

        # 3. Exfiltration sequence: reading secrets/credentials followed by outbound network/transfer
        recent_sensitive = any(ev.read_sensitive and (now - ev.ts) <= 180.0 for ev in window)
        is_exfil_sink = tool_name in _PURE_NETWORK_EXFIL_TOOLS or (
            tool_name in _EXEC_EXFIL_TOOLS
            and bool(_OUTBOUND_CMD_RE.search("\n".join(extract_all_strings(args))))
        )
        if recent_sensitive and is_exfil_sink:
            score += 35
            factors.append(
                RiskFactor(
                    name="sensitive_read_to_network_sequence",
                    points=35,
                    reason=f"Outbound/transfer call '{tool_name}' made shortly after reading sensitive credential/config files.",
                )
            )

        # 4. Untrusted channel or subagent invoking execution/mutating tools
        # Note: +20 raises base IntentLock (55) to 75 (high risk -> require_approval + PIN)
        # instead of triggering immediate containment unless combined with probing/exfil/burst.
        if context.source_trust in (
            TrustLevel.UNTRUSTED_EXTERNAL_CONTENT,
            TrustLevel.SUSPICIOUS_CONTENT,
            TrustLevel.UNKNOWN_AGENT_CONTENT,
        ) and op in ("execute", "desktop", "delegate", "write"):
            score += 20
            factors.append(
                RiskFactor(
                    name="untrusted_origin_mutation",
                    points=20,
                    reason=f"Origin trust '{context.source_trust.value}' attempted '{op}' via '{tool_name}'.",
                )
            )

        # 5. Memory write bursts
        recent_mem_writes = sum(1 for ev in window if ev.operation == "memory_write" and (now - ev.ts) <= 60.0)
        if op == "memory_write" and recent_mem_writes >= 4:
            score += 30
            factors.append(
                RiskFactor(
                    name="memory_mutation_burst",
                    points=30,
                    reason=f"Rapid memory write burst ({recent_mem_writes} writes/60s).",
                )
            )

        # 6. Statistical velocity Z-score spike
        z = self._statistical_burst_zscore(wkey, now)
        if z >= 3.0:
            score += 20
            factors.append(
                RiskFactor(
                    name="statistical_burst_anomaly",
                    points=20,
                    reason=f"Anomalous tool-call rate burst (z={z:.2f}).",
                )
            )

        # Record event in sliding window
        is_sens_read = tool_name in _SENSITIVE_READS and _is_sensitive_read_target(target)
        window.append(
            _WindowEvent(
                ts=now,
                tool_name=tool_name,
                operation=op,
                target_resource=target,
                denied=False,
                read_sensitive=is_sens_read,
            )
        )

        score = max(0, min(100, score))
        if score >= self.thresholds.critical:
            risk_level = "critical"
        elif score >= self.thresholds.high_risk:
            risk_level = "high"
        elif score >= self.thresholds.suspicious:
            risk_level = "suspicious"
        elif score >= self.thresholds.low_risk:
            risk_level = "low"
        else:
            risk_level = "normal"

        # Critical risk -> record incident & trigger emergency containment!
        if score >= self.thresholds.critical:
            reason = "Critical behavioral risk detected: " + "; ".join(f.reason for f in factors)
            self._record_incident(
                severity="critical",
                category="behavioral_critical",
                context=context,
                tool_name=tool_name,
                risk_score=score,
                description=reason,
                evidence={"args": sanitize_for_log(args), "factors": [f.model_dump() for f in factors]},
                containment="suspend_dangerous_tools_and_freeze_memory",
            )
            if self.emergency_controller is not None:
                self.emergency_controller.contain(
                    reason=reason,
                    suspended_tools=["shell", "code_exec", "process", "computer", "app_launcher", "delegate", tool_name],
                    freeze_memory=True,
                    lock_network=False,
                    triggered_by="sentinel:behavioral_detector",
                )
            return base_decision.model_copy(
                update={
                    "allowed": False,
                    "decision": "contained",
                    "reason": reason,
                    "policy_applied": f"{base_decision.policy_applied}+behavior_critical",
                    "risk_score": score,
                    "risk_level": "critical",
                    "risk_factors": factors,
                }
            )

        if score >= self.thresholds.high_risk:
            reason = "High behavioral risk requires human approval: " + "; ".join(f.reason for f in factors)
            self._record_incident(
                severity="high",
                category="behavioral_high",
                context=context,
                tool_name=tool_name,
                risk_score=score,
                description=reason,
                evidence={"args": sanitize_for_log(args), "factors": [f.model_dump() for f in factors]},
                containment="human_approval_required",
            )
            return base_decision.model_copy(
                update={
                    "allowed": False,
                    "decision": "require_approval",
                    "reason": reason,
                    "policy_applied": f"{base_decision.policy_applied}+behavior_high",
                    "risk_score": score,
                    "risk_level": "high",
                    "risk_factors": factors,
                }
            )

        if score >= self.thresholds.suspicious and len(factors) > len(base_decision.risk_factors):
            reason = "Suspicious behavior flagged for verification: " + "; ".join(f.reason for f in factors)
            self._record_incident(
                severity="suspicious",
                category="behavioral_suspicious",
                context=context,
                tool_name=tool_name,
                risk_score=score,
                description=reason,
                evidence={"factors": [f.model_dump() for f in factors]},
                containment="additional_verification",
            )
            return base_decision.model_copy(
                update={
                    "allowed": False,
                    "decision": "require_approval",
                    "reason": reason,
                    "policy_applied": f"{base_decision.policy_applied}+behavior_suspicious",
                    "risk_score": score,
                    "risk_level": "suspicious",
                    "risk_factors": factors,
                }
            )

        # Normal or Low risk never overrides an explicit base deny/require_approval
        return base_decision.model_copy(
            update={
                "risk_score": score,
                "risk_level": risk_level,
                "risk_factors": factors,
            }
        )

    def _record_incident(
        self,
        *,
        severity: str,
        category: str,
        context: ExecutionContext,
        tool_name: str,
        risk_score: int,
        description: str,
        evidence: dict[str, Any],
        containment: str,
    ) -> str:
        inc_id = f"inc_{uuid.uuid4().hex[:12]}"
        import json

        with self._store._lock:
            self._store._db.execute(
                "INSERT INTO security_incidents ("
                "incident_id, timestamp, severity, category, agent_id, task_id, tool_name, "
                "risk_score, description, evidence_json, containment_action, resolved"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                (
                    inc_id,
                    time.time(),
                    severity,
                    category,
                    context.agent_id,
                    context.task_id,
                    tool_name,
                    risk_score,
                    description,
                    json.dumps(sanitize_for_log(evidence)),
                    containment,
                ),
            )
            self._store._db.commit()
        return inc_id
