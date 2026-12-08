"""Complexity-Aware Semantic Model Auto-Router & Escalation Cascade.

Scores each incoming turn cleanly into `fast`, `balanced`, or `frontier` tiers using
zero-latency lexical, structural, tool-count, and context-size heuristics, then
orders configured `(transport, model_config)` candidates and automatically escalates
if a lightweight first-tier model produces an empty or helpless response.
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import re
from typing import Any, Literal, Optional, Sequence

from hermclaw.brain.model_catalog import ModelCatalog

RoutingMode = Literal["off", "auto", "cost_saver", "quality_first"]
ComplexityTier = Literal["fast", "balanced", "frontier"]

_VALID_MODES = {"off", "auto", "cost_saver", "quality_first"}

_CODE_SIGNAL_RE = re.compile(
    r"(```|traceback \(most recent call last\)|file \"[^\"]+\"|def\s+\w+\(|class\s+\w+|async\s+def\b|import\s+\w+)",
    re.IGNORECASE,
)

_FRONTIER_KEYWORDS = (
    "refactor",
    "architect",
    "architecture",
    "debug",
    "race condition",
    "deadlock",
    "concurrency",
    "security audit",
    "vulnerability",
    "optimize",
    "migrate",
    "worktree",
    "swarm",
    "consensus",
    "plan_verify",
    "root cause",
    "benchmark",
    "design doc",
    "tradeoff",
    "trade-off",
)

_BALANCED_KEYWORDS = (
    "summarize",
    "summary",
    "explain",
    "write ",
    "create ",
    "build ",
    "script",
    "compare",
    "search",
    "playbook",
    "schedule",
    "sql",
    "pytest",
    "api",
)

_GREETING_WORDS = {
    "hi",
    "hello",
    "hey",
    "thanks",
    "thank you",
    "ok",
    "okay",
    "ping",
    "bye",
    "good morning",
    "good evening",
}

_WEAK_REFUSAL_PHRASES = (
    "as an ai language model",
    "as an ai assistant, i cannot",
    "i don't have access to",
    "i cannot perform that action",
    "i am unable to assist",
)


@dataclasses.dataclass
class ComplexityAssessment:
    tier: ComplexityTier
    score: float
    reasons: list[str]


def classify_prompt_complexity(
    user_message: str,
    *,
    tools_count: int = 0,
    context_tokens: int = 0,
    message_count: int = 1,
) -> ComplexityAssessment:
    """Classify prompt complexity into `fast`, `balanced`, or `frontier`."""
    text = (user_message or "").strip()
    lower = text.lower()
    words = text.split()
    word_count = len(words)
    score = 0.22
    reasons: list[str] = []

    if word_count <= 6 and lower.rstrip("!?.") in _GREETING_WORDS:
        score -= 0.15
        reasons.append("short_greeting")
    elif word_count <= 8:
        reasons.append("short_prompt")
    elif word_count >= 140:
        score += 0.34
        reasons.append("long_detailed_prompt")
    elif word_count >= 45:
        score += 0.18
        reasons.append("moderate_prompt_length")

    if _CODE_SIGNAL_RE.search(text):
        score += 0.30
        reasons.append("code_or_traceback")

    frontier_hits = sum(1 for kw in _FRONTIER_KEYWORDS if kw in lower)
    if frontier_hits >= 2:
        score += 0.42
        reasons.append("multi_engineering_keywords")
    elif frontier_hits == 1:
        score += 0.28
        reasons.append("engineering_keyword")

    balanced_hits = sum(1 for kw in _BALANCED_KEYWORDS if kw in lower)
    if balanced_hits >= 1:
        score += min(0.22, 0.14 + 0.04 * (balanced_hits - 1))
        reasons.append("task_action_keyword")

    if tools_count >= 12:
        score += 0.10
        reasons.append("large_toolset")

    if context_tokens >= 16_000:
        score += 0.24
        reasons.append("heavy_context")
    elif context_tokens >= 5_000:
        score += 0.12
        reasons.append("medium_context")

    if message_count >= 12:
        score += 0.10
        reasons.append("deep_conversation")

    clamped = round(max(0.0, min(1.0, score)), 3)
    if clamped >= 0.68:
        tier: ComplexityTier = "frontier"
    elif clamped >= 0.35:
        tier = "balanced"
    else:
        tier = "fast"

    return ComplexityAssessment(tier=tier, score=clamped, reasons=reasons)


def score_model_capability(model_name: str, catalog: Optional[ModelCatalog] = None) -> tuple[int, float]:
    """Return `(tier_rank, est_input_cost_per_1m)` where tier_rank is `0=fast, 1=balanced, 2=frontier`."""
    cat = catalog or ModelCatalog()
    info = cat.resolve(model_name)
    in_cost = float(info.input_cost_per_1m) if info else 0.0
    name_low = (info.name if info else model_name).lower()

    # Check explicit light/mini/flash/haiku variants before checking base model names
    if any(tok in name_low for tok in ("-mini", "mini", "flash", "haiku", "nano", "lite", "8b", "7b")):
        return (1 if in_cost > 0 or "flash" in name_low or "mini" in name_low or "haiku" in name_low else 0), in_cost

    if any(tok in name_low for tok in ("opus", "sonnet", "gpt-4o", "o1", "o3", "2.5-pro", "r1", "reasoner")) or in_cost >= 1.5:
        return 2, in_cost

    if any(tok in name_low for tok in ("14b", "26b", "32b", "deepseek-chat")) or in_cost > 0:
        return 1, in_cost

    return 0, in_cost


def is_weak_response(text: str, tool_calls: Sequence[Any]) -> bool:
    """Detect trivially empty or unhelpful refusal text suitable for tier escalation."""
    if tool_calls:
        return False
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if len(cleaned) <= 140:
        low = cleaned.lower()
        return any(phrase in low for phrase in _WEAK_REFUSAL_PHRASES)
    return False


class SmartModelRouter:
    """Orders `(transport, model_config)` candidates per turn complexity and handles escalations."""

    def __init__(self, mode: Optional[str] = None, catalog: Optional[ModelCatalog] = None) -> None:
        raw_mode = mode if mode is not None else os.environ.get("HERMCLAW_AUTO_ROUTE", "off")
        cleaned = str(raw_mode or "off").strip().lower()
        self.mode: RoutingMode = cleaned if cleaned in _VALID_MODES else "off"  # type: ignore[assignment]
        self.catalog = catalog or ModelCatalog()
        self.route_counts: dict[str, int] = {"fast": 0, "balanced": 0, "frontier": 0}
        self.escalations: int = 0
        self.history: list[dict[str, Any]] = []

    def set_mode(self, mode: str) -> RoutingMode:
        cleaned = str(mode or "").strip().lower()
        if cleaned not in _VALID_MODES:
            raise ValueError(f"Invalid routing mode {mode!r}. Expected one of: {', '.join(sorted(_VALID_MODES))}.")
        self.mode = cleaned  # type: ignore[assignment]
        return self.mode

    def select_candidates(
        self,
        candidates: list[tuple[Any, Any]],
        *,
        user_message: str = "",
        tools_count: int = 0,
        context_tokens: int = 0,
        message_count: int = 1,
    ) -> tuple[list[tuple[Any, Any]], ComplexityAssessment]:
        assessment = classify_prompt_complexity(
            user_message,
            tools_count=tools_count,
            context_tokens=context_tokens,
            message_count=message_count,
        )
        if self.mode == "off" or len(candidates) <= 1:
            self._record_decision(assessment, candidates[0][1].model_name if candidates else "none", escalated=False)
            return list(candidates), assessment

        scored: list[tuple[tuple[Any, ...], int, tuple[Any, Any]]] = []
        for idx, pair in enumerate(candidates):
            model_name = getattr(pair[1], "model_name", str(pair[1]))
            tier_rank, cost = score_model_capability(model_name, self.catalog)

            if self.mode == "cost_saver" or (self.mode == "auto" and assessment.tier == "fast"):
                key = (tier_rank, cost, idx)
            elif self.mode == "auto" and assessment.tier == "balanced":
                key = (abs(tier_rank - 1), cost, idx)
            else:  # quality_first or auto+frontier
                key = (-tier_rank, -cost, idx)

            scored.append((key, idx, pair))

        scored.sort(key=lambda item: item[0])
        ordered = [item[2] for item in scored]
        chosen_name = getattr(ordered[0][1], "model_name", "unknown")
        self._record_decision(assessment, chosen_name, escalated=False)
        return ordered, assessment

    def should_escalate(
        self,
        response_text: str,
        tool_calls: Sequence[Any],
        attempt_index: int,
        total_candidates: int,
    ) -> bool:
        if self.mode == "off":
            return False
        if attempt_index + 1 >= total_candidates:
            return False
        return is_weak_response(response_text, tool_calls)

    def note_escalation(self, from_model: str, to_model: str, reason: str) -> None:
        self.escalations += 1
        self.history.append({
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "event": "escalation",
            "from_model": from_model,
            "to_model": to_model,
            "reason": reason,
        })
        if len(self.history) > 40:
            self.history = self.history[-40:]

    def _record_decision(self, assessment: ComplexityAssessment, chosen_model: str, *, escalated: bool) -> None:
        self.route_counts[assessment.tier] = self.route_counts.get(assessment.tier, 0) + 1
        self.history.append({
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "event": "route",
            "mode": self.mode,
            "tier": assessment.tier,
            "score": assessment.score,
            "reasons": assessment.reasons,
            "chosen_model": chosen_model,
            "escalated": escalated,
        })
        if len(self.history) > 40:
            self.history = self.history[-40:]

    def summary(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "route_counts": dict(self.route_counts),
            "escalations": self.escalations,
            "recent_decisions": list(self.history[-15:]),
        }
