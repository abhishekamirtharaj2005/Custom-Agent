"""Budget Guard: AI spending caps, early threshold warnings, and cost-spike alerts."""

from __future__ import annotations

import collections
import dataclasses
import datetime
import threading
import time
from typing import Any, Callable, Deque, Optional

from hermclaw.sentinel.store import SentinelStore


@dataclasses.dataclass
class BudgetSettings:
    daily_limit_usd: Optional[float] = None
    monthly_limit_usd: Optional[float] = None
    per_turn_warn_usd: Optional[float] = None
    warn_at_percent: int = 80
    pause_on_limit: bool = True
    spike_multiplier: float = 3.0


def _period_eval(spent_usd: float, limit_usd: Optional[float], warn_at_percent: int) -> dict[str, Any]:
    spent = round(max(0.0, float(spent_usd or 0.0)), 6)
    if limit_usd is None or float(limit_usd) <= 0.0:
        return {
            "configured": False,
            "limit_usd": None,
            "spent_usd": spent,
            "remaining_usd": None,
            "percent": 0.0,
            "warning": False,
            "exceeded": False,
        }
    lim = round(float(limit_usd), 6)
    pct = round((spent / lim) * 100.0, 1)
    exceeded = spent >= lim
    warning = (not exceeded) and pct >= float(warn_at_percent)
    return {
        "configured": True,
        "limit_usd": lim,
        "spent_usd": spent,
        "remaining_usd": round(max(0.0, lim - spent), 6),
        "percent": min(pct, 999.9),
        "warning": warning,
        "exceeded": exceeded,
    }


class BudgetGuard:
    """Tracks AI API spend against operator limits outside the LLM."""

    def __init__(
        self,
        store: Optional[SentinelStore] = None,
        *,
        settings: Optional[BudgetSettings] = None,
        event_emitter: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> None:
        self._store = store
        self.settings = settings or BudgetSettings()
        self._emit_event = event_emitter
        self._lock = threading.RLock()
        self._sent_alert_keys: set[str] = set()
        self._recent_alerts: Deque[dict[str, Any]] = collections.deque(maxlen=40)

    def update_settings(
        self,
        *,
        daily_limit_usd: Optional[float] = None,
        monthly_limit_usd: Optional[float] = None,
        per_turn_warn_usd: Optional[float] = None,
        warn_at_percent: Optional[int] = None,
        pause_on_limit: Optional[bool] = None,
        spike_multiplier: Optional[float] = None,
        clear_fields: Optional[set[str]] = None,
    ) -> BudgetSettings:
        clear = clear_fields or set()
        with self._lock:
            if "daily_limit_usd" in clear:
                self.settings.daily_limit_usd = None
            elif daily_limit_usd is not None:
                self.settings.daily_limit_usd = float(daily_limit_usd)

            if "monthly_limit_usd" in clear:
                self.settings.monthly_limit_usd = None
            elif monthly_limit_usd is not None:
                self.settings.monthly_limit_usd = float(monthly_limit_usd)

            if "per_turn_warn_usd" in clear:
                self.settings.per_turn_warn_usd = None
            elif per_turn_warn_usd is not None:
                self.settings.per_turn_warn_usd = float(per_turn_warn_usd)

            if warn_at_percent is not None:
                self.settings.warn_at_percent = max(1, min(99, int(warn_at_percent)))
            if pause_on_limit is not None:
                self.settings.pause_on_limit = bool(pause_on_limit)
            if spike_multiplier is not None:
                self.settings.spike_multiplier = max(1.5, min(20.0, float(spike_multiplier)))

            self._sent_alert_keys.clear()
            return dataclasses.replace(self.settings)

    def reset_alert_state(self) -> None:
        with self._lock:
            self._sent_alert_keys.clear()

    def get_config_dict(self) -> dict[str, Any]:
        with self._lock:
            s = self.settings
            return {
                "daily_limit_usd": s.daily_limit_usd,
                "monthly_limit_usd": s.monthly_limit_usd,
                "per_turn_warn_usd": s.per_turn_warn_usd,
                "warn_at_percent": s.warn_at_percent,
                "pause_on_limit": s.pause_on_limit,
                "spike_multiplier": s.spike_multiplier,
            }

    def evaluate_status(self, spend: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = dataclasses.replace(self.settings)

        daily = _period_eval(float(spend.get("today_usd", 0.0) or 0.0), cfg.daily_limit_usd, cfg.warn_at_percent)
        monthly = _period_eval(float(spend.get("month_usd", 0.0) or 0.0), cfg.monthly_limit_usd, cfg.warn_at_percent)
        any_exceeded = daily["exceeded"] or monthly["exceeded"]
        any_warning = daily["warning"] or monthly["warning"]
        paused = bool(any_exceeded and cfg.pause_on_limit)

        if paused:
            state = "paused"
            which = "daily" if daily["exceeded"] else "monthly"
            banner = (
                f"Spending limit reached ({which} budget used up). "
                "Paid cloud AI turns are paused; free local models ($0.00) still work."
            )
        elif any_exceeded:
            state = "limit_reached"
            which = "daily" if daily["exceeded"] else "monthly"
            banner = f"You reached your {which} spending limit (pause on limit is OFF, so runs continue)."
        elif any_warning:
            state = "warning"
            top_pct = max(daily["percent"], monthly["percent"])
            banner = f"Heads up: you have used {top_pct:.0f}% of your configured AI spending limit."
        else:
            state = "ok"
            if daily["configured"] or monthly["configured"]:
                banner = "Spending is within your configured limits."
            else:
                banner = "No spending limit set yet — tracking your usage automatically."

        return {
            "state": state,
            "can_run_paid": not paused,
            "banner_message": banner,
            "config": {
                "daily_limit_usd": cfg.daily_limit_usd,
                "monthly_limit_usd": cfg.monthly_limit_usd,
                "per_turn_warn_usd": cfg.per_turn_warn_usd,
                "warn_at_percent": cfg.warn_at_percent,
                "pause_on_limit": cfg.pause_on_limit,
                "spike_multiplier": cfg.spike_multiplier,
            },
            "spend": {
                "today_usd": round(float(spend.get("today_usd", 0.0) or 0.0), 6),
                "today_tokens": int(spend.get("today_tokens", 0) or 0),
                "today_turns": int(spend.get("today_turns", 0) or 0),
                "month_usd": round(float(spend.get("month_usd", 0.0) or 0.0), 6),
                "month_tokens": int(spend.get("month_tokens", 0) or 0),
                "month_turns": int(spend.get("month_turns", 0) or 0),
                "avg_paid_turn_usd": round(float(spend.get("avg_paid_turn_usd", 0.0) or 0.0), 6),
                "last_turn": spend.get("last_turn"),
            },
            "daily": daily,
            "monthly": monthly,
        }

    def check_before_turn(
        self,
        spend: dict[str, Any],
        *,
        model_is_free: bool = False,
        session_id: str = "",
    ) -> tuple[bool, Optional[str]]:
        """Block a new paid turn cleanly before calling an LLM API if budget is exhausted."""
        if model_is_free:
            return True, None
        status = self.evaluate_status(spend)
        if status["can_run_paid"]:
            return True, None

        reasons: list[str] = []
        if status["daily"]["exceeded"]:
            reasons.append(
                f"Today's spending (${status['daily']['spent_usd']:.4f}) reached your "
                f"${status['daily']['limit_usd']:.2f} daily limit."
            )
        if status["monthly"]["exceeded"]:
            reasons.append(
                f"This month's spending (${status['monthly']['spent_usd']:.4f}) reached your "
                f"${status['monthly']['limit_usd']:.2f} monthly limit."
            )
        msg = (
            "⏸️ **Paused by Spending Limit**\n\n"
            + " ".join(reasons)
            + "\n\nYou can raise the limit or uncheck *Pause paid AI runs* inside "
            "**SEC-12 // SENTINEL -> 💰 Spending & Limits**."
        )
        self._emit_alert(
            dedupe_key=f"blocked:{datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d:%H')}:{session_id}",
            level="critical",
            kind="limit_blocked",
            title="Turn Paused — Spending Limit Reached",
            message=" ".join(reasons),
            session_id=session_id,
            dedupe=False,
        )
        return False, msg

    def record_turn_spend(
        self,
        *,
        spend: dict[str, Any],
        turn_cost_usd: float,
        model_name: str,
        session_id: str = "",
    ) -> list[dict[str, Any]]:
        """Evaluate newly recorded turn spend for threshold warnings, breaches, and spikes."""
        status = self.evaluate_status(spend)
        cfg = status["config"]
        today_key = str(spend.get("today_date") or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"))
        month_key = str(spend.get("month_prefix") or today_key[:7])
        emitted: list[dict[str, Any]] = []

        def _maybe(dedupe_key: Optional[str], level: str, kind: str, title: str, message: str) -> None:
            alert = self._emit_alert(
                dedupe_key=dedupe_key or f"{kind}:{time.time()}",
                level=level,
                kind=kind,
                title=title,
                message=message,
                session_id=session_id,
                model=model_name,
                turn_cost_usd=turn_cost_usd,
                dedupe=(dedupe_key is not None),
            )
            if alert is not None:
                emitted.append(alert)

        if status["daily"]["exceeded"]:
            _maybe(
                f"daily:exceeded:{today_key}",
                "critical",
                "daily_limit_reached",
                "Daily Spending Limit Reached",
                f"Spent ${status['daily']['spent_usd']:.4f} today (limit: ${status['daily']['limit_usd']:.2f}).",
            )
        elif status["daily"]["warning"]:
            _maybe(
                f"daily:warn:{today_key}:{cfg['warn_at_percent']}",
                "warning",
                "daily_limit_warning",
                f"Daily Budget {status['daily']['percent']:.0f}% Used",
                f"Spent ${status['daily']['spent_usd']:.4f} of your ${status['daily']['limit_usd']:.2f} daily limit.",
            )

        if status["monthly"]["exceeded"]:
            _maybe(
                f"monthly:exceeded:{month_key}",
                "critical",
                "monthly_limit_reached",
                "Monthly Spending Limit Reached",
                f"Spent ${status['monthly']['spent_usd']:.4f} this month (limit: ${status['monthly']['limit_usd']:.2f}).",
            )
        elif status["monthly"]["warning"]:
            _maybe(
                f"monthly:warn:{month_key}:{cfg['warn_at_percent']}",
                "warning",
                "monthly_limit_warning",
                f"Monthly Budget {status['monthly']['percent']:.0f}% Used",
                f"Spent ${status['monthly']['spent_usd']:.4f} of your ${status['monthly']['limit_usd']:.2f} monthly limit.",
            )

        per_turn_cap = cfg.get("per_turn_warn_usd")
        if per_turn_cap is not None and float(per_turn_cap) > 0 and turn_cost_usd >= float(per_turn_cap):
            _maybe(
                None,
                "warning",
                "single_turn_cost",
                "Expensive Reply Alert",
                f"One turn on {model_name} cost ${turn_cost_usd:.4f} (your per-turn alert is ${float(per_turn_cap):.2f}).",
            )

        prev_count = int(spend.get("prior_paid_count", 0) or 0)
        prev_avg = float(spend.get("prev_paid_avg_usd", 0.0) or 0.0)
        mult = float(cfg.get("spike_multiplier", 3.0) or 3.0)
        if prev_count >= 3 and prev_avg > 0 and turn_cost_usd >= 0.01 and turn_cost_usd >= (prev_avg * mult):
            _maybe(
                None,
                "warning",
                "cost_spike",
                "Unusual Spending Spike",
                f"This turn on {model_name} cost ${turn_cost_usd:.4f} (~{turn_cost_usd / prev_avg:.1f}x your ${prev_avg:.4f} average).",
            )

        return emitted

    def _emit_alert(
        self,
        *,
        dedupe_key: str,
        level: str,
        kind: str,
        title: str,
        message: str,
        session_id: str = "",
        model: str = "",
        turn_cost_usd: Optional[float] = None,
        dedupe: bool = True,
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            if dedupe and dedupe_key in self._sent_alert_keys:
                return None
            if dedupe:
                self._sent_alert_keys.add(dedupe_key)
            alert = {
                "ts": time.time(),
                "level": level,
                "kind": kind,
                "title": title,
                "message": message,
                "model": model,
                "turn_cost_usd": round(float(turn_cost_usd), 6) if turn_cost_usd is not None else None,
            }
            self._recent_alerts.appendleft(alert)

        if self._store is not None:
            try:
                is_crit = level == "critical"
                self._store.append_audit_event(
                    profile="default",
                    agent_id="system",
                    principal_id="budget-guard",
                    session_id=session_id or None,
                    tool_name="budget_guard",
                    requested_action=kind,
                    target_resource=model or "budget",
                    authorization_result="deny" if kind == "limit_blocked" else "allow",
                    risk_score=75 if is_crit else 45,
                    risk_level="high" if is_crit else "suspicious",
                    policy_applied=f"budget:{kind}",
                    execution_outcome="blocked" if kind == "limit_blocked" else "alert",
                    details={
                        "title": title,
                        "human_summary": message,
                        "level": level,
                        "kind": kind,
                        "turn_cost_usd": turn_cost_usd,
                    },
                )
            except Exception:
                pass

        if self._emit_event is not None:
            try:
                self._emit_event({"type": "budget_alert", **alert})
            except Exception:
                pass
        return alert

    def get_recent_alerts(self, limit: int = 20) -> list[dict[str, Any]]:
        alerts: list[dict[str, Any]] = []
        if self._store is not None:
            try:
                rows = self._store.query_audit_events(tool_name="budget_guard", limit=limit)
                for r in rows:
                    det = r.get("details") or {}
                    alerts.append({
                        "ts": r.get("timestamp"),
                        "level": det.get("level") or ("critical" if r.get("risk_level") == "high" else "warning"),
                        "kind": det.get("kind") or r.get("requested_action"),
                        "title": det.get("title") or "Spending Alert",
                        "message": det.get("human_summary") or det.get("reason") or "",
                        "model": r.get("target_resource") or "",
                        "turn_cost_usd": det.get("turn_cost_usd"),
                    })
                if alerts:
                    return alerts[:limit]
            except Exception:
                pass
        with self._lock:
            return list(self._recent_alerts)[:limit]
