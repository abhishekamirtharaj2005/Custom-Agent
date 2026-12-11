"""Core data models, trust classifications, execution context, and enums for SENTINEL."""

from __future__ import annotations

import contextvars
import dataclasses
import hashlib
import time
import uuid
from contextlib import contextmanager
from enum import Enum
from typing import Any, Iterator, Literal, Optional

from pydantic import BaseModel, Field


class TrustLevel(str, Enum):
    """Information provenance trust classifications ordered from highest to lowest."""

    SYSTEM_POLICY = "SYSTEM_POLICY"
    USER_AUTHORIZED = "USER_AUTHORIZED"
    TRUSTED_LOCAL_CONFIGURATION = "TRUSTED_LOCAL_CONFIGURATION"
    VERIFIED_EXTERNAL_DATA = "VERIFIED_EXTERNAL_DATA"
    UNKNOWN_AGENT_CONTENT = "UNKNOWN_AGENT_CONTENT"
    UNTRUSTED_EXTERNAL_CONTENT = "UNTRUSTED_EXTERNAL_CONTENT"
    SUSPICIOUS_CONTENT = "SUSPICIOUS_CONTENT"


TRUST_RANK: dict[TrustLevel, int] = {
    TrustLevel.SYSTEM_POLICY: 6,
    TrustLevel.USER_AUTHORIZED: 5,
    TrustLevel.TRUSTED_LOCAL_CONFIGURATION: 4,
    TrustLevel.VERIFIED_EXTERNAL_DATA: 3,
    TrustLevel.UNKNOWN_AGENT_CONTENT: 2,
    TrustLevel.UNTRUSTED_EXTERNAL_CONTENT: 1,
    TrustLevel.SUSPICIOUS_CONTENT: 0,
}


def min_trust(*levels: TrustLevel) -> TrustLevel:
    """Return the lowest trust level among *levels* (least-trust monotonicity)."""
    if not levels:
        return TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
    return min(levels, key=lambda lvl: TRUST_RANK.get(lvl, 0))


def compute_integrity_hash(data: str | bytes | None) -> Optional[str]:
    """Compute SHA-256 integrity digest for string/bytes payloads."""
    if data is None:
        return None
    raw = data.encode("utf-8", errors="replace") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


class TrustDNA(BaseModel):
    """Provenance metadata carried by instructions, tool results, files, memories, and messages."""

    source_id: str = Field(default_factory=lambda: f"src_{uuid.uuid4().hex[:12]}")
    source_type: str = "unknown"
    origin: str = "unknown"
    trust_classification: TrustLevel = TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
    timestamp: float = Field(default_factory=time.time)
    parent_refs: list[str] = Field(default_factory=list)
    integrity_hash: Optional[str] = None
    processing_history: list[str] = Field(default_factory=list)
    taint_flags: list[str] = Field(default_factory=list)


class IntentLock(BaseModel):
    """Task-scoped, cryptographically signed authorization policy independent of the LLM."""

    lock_id: str = Field(default_factory=lambda: f"lock_{uuid.uuid4().hex[:12]}")
    session_id: str = ""
    task_id: str = Field(default_factory=lambda: f"task_{uuid.uuid4().hex[:10]}")
    profile: str = "default"
    agent_id: str = "primary"
    principal_id: str = "owner:local"
    objective: str = ""
    permitted_tools: list[str] = Field(default_factory=list)
    permitted_operations: list[str] = Field(default_factory=list)
    prohibited_operations: list[str] = Field(default_factory=list)
    allowed_paths: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    source_trust: TrustLevel = TrustLevel.USER_AUTHORIZED
    status: Literal["active", "expired", "revoked", "suspended"] = "active"
    created_at: float = Field(default_factory=time.time)
    expires_at: float = Field(default_factory=lambda: time.time() + 1800.0)
    signature: str = ""
    revoked_reason: Optional[str] = None


class PermissionRule(BaseModel):
    """Declarative least-privilege rule evaluated outside the LLM."""

    rule_id: str = Field(default_factory=lambda: f"rule_{uuid.uuid4().hex[:10]}")
    priority: int = 100
    effect: Literal["allow", "deny", "require_approval"] = "deny"
    principal_pattern: str = "*"
    tool_pattern: str = "*"
    action_pattern: str = "*"
    resource_pattern: str = "*"
    conditions: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    created_by: str = "system"
    created_at: float = Field(default_factory=time.time)
    expires_at: Optional[float] = None


class RiskFactor(BaseModel):
    """Single deterministic or statistical signal contributing to a risk score."""

    name: str
    points: int
    reason: str


class GatewayDecision(BaseModel):
    """Result of SENTINEL pre-authorization checks before tool execution."""

    allowed: bool
    decision: Literal["allow", "deny", "require_approval", "contained"] = "deny"
    reason: str = ""
    policy_applied: str = ""
    matched_rules: list[str] = Field(default_factory=list)
    risk_score: int = 0
    risk_level: Literal["normal", "low", "suspicious", "high", "critical"] = "normal"
    risk_factors: list[RiskFactor] = Field(default_factory=list)
    approval_id: Optional[str] = None
    requires_snapshot: bool = False
    operation: str = "execute"
    target_resource: str = ""


class ApprovalRequest(BaseModel):
    """Human-in-the-loop authorization request for gated or out-of-lock operations."""

    approval_id: str = Field(default_factory=lambda: f"apr_{uuid.uuid4().hex[:12]}")
    task_id: str = ""
    agent_id: str = "primary"
    tool_name: str
    action: str
    target_resource: str = ""
    args_summary: dict[str, Any] = Field(default_factory=dict)
    reason: str
    risk_score: int = 0
    diff_preview: Optional[str] = None
    reversible: bool = False
    requires_pin: bool = False
    pin_category: Optional[str] = None
    pin_hint: Optional[str] = None
    status: Literal["pending", "approved", "denied", "expired"] = "pending"
    decided_by: Optional[str] = None
    created_at: float = Field(default_factory=time.time)
    expires_at: float = Field(default_factory=lambda: time.time() + 120.0)
    decided_at: Optional[float] = None


class SentinelAuditEvent(BaseModel):
    """Structured record written into SENTINEL's append-only hash-chained audit ledger."""

    event_id: str = Field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:14]}")
    timestamp: str
    profile: str
    agent_id: str
    principal_id: str
    task_id: Optional[str] = None
    session_id: Optional[str] = None
    tool_name: Optional[str] = None
    requested_action: str
    target_resource: Optional[str] = None
    authorization_result: str
    risk_score: int = 0
    risk_level: str = "normal"
    trust_classification: Optional[str] = None
    trust_provenance: dict[str, Any] = Field(default_factory=dict)
    policy_applied: str = ""
    approval_id: Optional[str] = None
    execution_outcome: str = "pending"
    details: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str = ""
    entry_hash: str = ""


@dataclasses.dataclass
class ExecutionContext:
    """Out-of-band identity and provenance context attached to an execution turn or API call."""

    principal_id: str = "owner:local"
    agent_id: str = "primary"
    profile: str = "default"
    session_id: Optional[str] = None
    task_id: Optional[str] = None
    channel: str = "direct"
    source_trust: TrustLevel = TrustLevel.USER_AUTHORIZED
    interactive_approver: bool = False
    intent_lock_id: Optional[str] = None
    parent_agent_id: Optional[str] = None
    workspace_scope: Optional[str] = None
    active_skill_allowed_tools: Optional[list[str]] = None
    is_background: bool = False
    surface: str = "agent"  # agent | playbook | plan_verify | mcp_server | dashboard | scheduler
    scheduled_job_id: Optional[str] = None
    scheduled_job_prompt: Optional[str] = None


_CURRENT_CONTEXT: contextvars.ContextVar[Optional[ExecutionContext]] = contextvars.ContextVar(
    "sentinel_execution_context", default=None
)


def get_current_context() -> Optional[ExecutionContext]:
    """Return the active SENTINEL ExecutionContext for this async task/thread."""
    return _CURRENT_CONTEXT.get()


def set_current_context(ctx: Optional[ExecutionContext]) -> contextvars.Token[Optional[ExecutionContext]]:
    """Bind an ExecutionContext to the active execution scope."""
    return _CURRENT_CONTEXT.set(ctx)


def reset_current_context(token: contextvars.Token[Optional[ExecutionContext]]) -> None:
    """Restore the previous ExecutionContext."""
    _CURRENT_CONTEXT.reset(token)


@contextmanager
def use_execution_context(ctx: ExecutionContext) -> Iterator[ExecutionContext]:
    """Context manager scoping *ctx* cleanly across sync/async code blocks."""
    token = set_current_context(ctx)
    try:
        yield ctx
    finally:
        reset_current_context(token)
