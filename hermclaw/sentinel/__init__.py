"""SENTINEL: Autonomous AI Agent Security & Defense Layer for Hermclaw."""

from hermclaw.sentinel.agent_isolation import AgentIsolationManager
from hermclaw.sentinel.behavior import BehaviorThresholds, BehavioralDeviationDetector
from hermclaw.sentinel.emergency import EmergencyController
from hermclaw.sentinel.gateway import SentinelGateway
from hermclaw.sentinel.intent_lock import IntentLockEngine
from hermclaw.sentinel.memory_guard import MemoryGuard, MemoryWriteDenied
from hermclaw.sentinel.models import (
    ApprovalRequest,
    ExecutionContext,
    GatewayDecision,
    IntentLock,
    PermissionRule,
    RiskFactor,
    SentinelAuditEvent,
    TrustDNA,
    TrustLevel,
    get_current_context,
    reset_current_context,
    set_current_context,
    use_execution_context,
)
from hermclaw.sentinel.permissions import OpaPolicyAdapter, PermissionEngine
from hermclaw.sentinel.recovery import ReversibleActionEngine
from hermclaw.sentinel.store import SentinelStore, sanitize_for_log
from hermclaw.sentinel.trust_dna import TrustDNAEngine

__all__ = [
    "AgentIsolationManager",
    "ApprovalRequest",
    "BehaviorThresholds",
    "BehavioralDeviationDetector",
    "EmergencyController",
    "ExecutionContext",
    "GatewayDecision",
    "IntentLock",
    "IntentLockEngine",
    "MemoryGuard",
    "MemoryWriteDenied",
    "OpaPolicyAdapter",
    "PermissionEngine",
    "PermissionRule",
    "ReversibleActionEngine",
    "RiskFactor",
    "SentinelAuditEvent",
    "SentinelGateway",
    "SentinelStore",
    "TrustDNA",
    "TrustDNAEngine",
    "TrustLevel",
    "get_current_context",
    "reset_current_context",
    "sanitize_for_log",
    "set_current_context",
    "use_execution_context",
]
