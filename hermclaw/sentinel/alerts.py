"""Phone & Chat Alert Notifier: sends high-priority SENTINEL alerts to Telegram, Discord, Slack, or HTTPS webhooks."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import structlog

from hermclaw.config import hermclaw_home
from hermclaw.security.secrets import resolve_env_ref
from hermclaw.security.url_safety import UnsafeURLError, validate_url
from hermclaw.sentinel.store import sanitize_for_log

logger = structlog.get_logger(__name__)


@dataclasses.dataclass
class AlertSettings:
    enabled: bool = False
    notify_on_block: bool = True
    notify_on_emergency: bool = True
    notify_on_budget: bool = True
    notify_on_approval: bool = False
    telegram_chat_id: Optional[str] = None
    telegram_bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    discord_webhook_url_env: str = "SENTINEL_DISCORD_WEBHOOK_URL"
    slack_webhook_url_env: str = "SENTINEL_SLACK_WEBHOOK_URL"
    custom_webhook_url_env: str = "SENTINEL_ALERT_WEBHOOK_URL"
    min_risk_score: int = 60


def _read_env_fallback(var_name: str, home_dir: Optional[Path] = None) -> Optional[str]:
    val = resolve_env_ref(var_name)
    if val:
        return val
    env_file = (home_dir or hermclaw_home()) / ".env"
    if not env_file.exists():
        return None
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, _, raw_v = stripped.partition("=")
            if k.strip() == var_name:
                cleaned = raw_v.strip().strip('"').strip("'")
                return cleaned or None
    except Exception:
        return None
    return None


class AlertNotifier:
    """Delivers concise plain-English security alerts to configured chat/webhook targets."""

    def __init__(
        self,
        settings: Optional[AlertSettings] = None,
        *,
        home_provider: Callable[[], Path] = hermclaw_home,
        cooldown_seconds: float = 15.0,
        client_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.settings = settings or AlertSettings()
        self._home_provider = home_provider
        self._cooldown_seconds = float(cooldown_seconds)
        self._client_factory = client_factory
        self._lock = threading.RLock()
        self._recent_sent: dict[str, float] = {}
        self._last_delivery: Optional[dict[str, Any]] = None

    def update_settings(self, **kwargs: Any) -> AlertSettings:
        with self._lock:
            for field_name in (
                "enabled",
                "notify_on_block",
                "notify_on_emergency",
                "notify_on_budget",
                "notify_on_approval",
                "telegram_chat_id",
                "telegram_bot_token_env",
                "discord_webhook_url_env",
                "slack_webhook_url_env",
                "custom_webhook_url_env",
                "min_risk_score",
            ):
                if field_name in kwargs:
                    val = kwargs[field_name]
                    if field_name == "telegram_chat_id":
                        val = str(val).strip() if val is not None and str(val).strip() else None
                    elif field_name == "min_risk_score":
                        val = max(0, min(100, int(val)))
                    setattr(self.settings, field_name, val)
            return dataclasses.replace(self.settings)

    def _resolve_targets(self) -> dict[str, Any]:
        with self._lock:
            s = dataclasses.replace(self.settings)
        home = self._home_provider()
        tg_token = _read_env_fallback(s.telegram_bot_token_env, home)
        tg_chat = (s.telegram_chat_id or _read_env_fallback("SENTINEL_TELEGRAM_CHAT_ID", home) or "").strip() or None
        discord_url = _read_env_fallback(s.discord_webhook_url_env, home)
        slack_url = _read_env_fallback(s.slack_webhook_url_env, home)
        custom_url = _read_env_fallback(s.custom_webhook_url_env, home)
        return {
            "telegram_bot_token": tg_token,
            "telegram_chat_id": tg_chat,
            "discord_webhook_url": discord_url,
            "slack_webhook_url": slack_url,
            "custom_webhook_url": custom_url,
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            s = dataclasses.replace(self.settings)
            last = dict(self._last_delivery) if self._last_delivery else None
        targets = self._resolve_targets()
        return {
            "enabled": bool(s.enabled),
            "notify_on_block": bool(s.notify_on_block),
            "notify_on_emergency": bool(s.notify_on_emergency),
            "notify_on_budget": bool(s.notify_on_budget),
            "notify_on_approval": bool(s.notify_on_approval),
            "min_risk_score": int(s.min_risk_score),
            "telegram_chat_id": targets["telegram_chat_id"] or "",
            "channels": {
                "telegram": bool(targets["telegram_bot_token"] and targets["telegram_chat_id"]),
                "discord": bool(targets["discord_webhook_url"]),
                "slack": bool(targets["slack_webhook_url"]),
                "custom": bool(targets["custom_webhook_url"]),
            },
            "last_delivery": last,
        }

    def _should_send_for_event(self, event: dict[str, Any]) -> Optional[tuple[str, str, str]]:
        with self._lock:
            s = dataclasses.replace(self.settings)
        if not s.enabled or not isinstance(event, dict):
            return None

        ev_type = str(event.get("type") or "")
        if ev_type == "tool_blocked":
            if not s.notify_on_block:
                return None
            if str(event.get("tool_name") or "") == "budget_guard":
                return None
            risk = int(event.get("risk_score") or 0)
            if risk < int(s.min_risk_score):
                return None
            tool = event.get("tool_name") or "tool"
            reason = str(sanitize_for_log(str(event.get("reason") or "Blocked by safety rule")))[:240]
            return ("warning", f"Blocked {tool} (risk {risk})", reason)

        if ev_type == "emergency_state":
            if not s.notify_on_emergency:
                return None
            emg = event.get("emergency") if isinstance(event.get("emergency"), dict) else event
            mode = str(emg.get("mode") or "").lower()
            reason = str(sanitize_for_log(str(emg.get("reason") or "Operator or automatic trigger")))[:240]
            if mode in ("contained", "containment", "kill_switch"):
                label = "Kill Switch Activated" if mode == "kill_switch" else "Contained Mode Activated"
                return ("critical", label, reason)
            if mode == "normal":
                return ("info", "Normal Operations Resumed", reason)
            return None

        if ev_type == "budget_alert":
            if not s.notify_on_budget:
                return None
            level = str(event.get("level") or "warning")
            title = str(event.get("title") or "Spending Alert")
            msg = str(sanitize_for_log(str(event.get("message") or "")))[:240]
            return (level, title, msg)

        if ev_type == "approval_required":
            if not s.notify_on_approval:
                return None
            ap = event.get("approval") if isinstance(event.get("approval"), dict) else event
            tool = ap.get("tool_name") or "tool"
            reason = str(sanitize_for_log(str(ap.get("reason") or "Waiting for your approval")))[:240]
            return ("warning", f"Approval Needed: {tool}", reason)

        return None

    def dispatch_event(self, event: dict[str, Any]) -> bool:
        """Schedule async alert delivery for matching SENTINEL events when loop is active."""
        matched = self._should_send_for_event(event)
        if matched is None:
            return False
        level, title, body = matched
        dedupe_key = f"{level}:{title}:{body[:80]}"
        now = time.time()
        with self._lock:
            last_ts = self._recent_sent.get(dedupe_key)
            if last_ts is not None and (now - last_ts) < self._cooldown_seconds:
                return False
            self._recent_sent[dedupe_key] = now
            if len(self._recent_sent) > 100:
                cutoff = now - max(self._cooldown_seconds, 60.0)
                self._recent_sent = {k: v for k, v in self._recent_sent.items() if v >= cutoff}

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.send_alert(title=title, message=body, level=level))
            return True
        except RuntimeError:
            return False

    async def send_test_alert(self) -> dict[str, Any]:
        """Deliver an explicit test alert across all configured channels."""
        return await self.send_alert(
            title="Test Alert Connected",
            message="Hermclaw SENTINEL phone/chat alerts are working! High-risk blocks, spending alerts, and emergency pauses can notify you here.",
            level="info",
            ignore_disabled=True,
        )

    @staticmethod
    def _validate_webhook(url: str) -> str:
        clean = str(url or "").strip()
        if not clean.lower().startswith("https://"):
            raise UnsafeURLError("Alert webhooks must use HTTPS.")
        return validate_url(clean, allow_private=False)

    async def _post_json(self, client: Any, url: str, payload: dict[str, Any]) -> None:
        resp = await client.post(url, json=payload)
        if hasattr(resp, "raise_for_status"):
            resp.raise_for_status()

    async def send_alert(
        self,
        *,
        title: str,
        message: str,
        level: str = "warning",
        ignore_disabled: bool = False,
    ) -> dict[str, Any]:
        """Send an alert notification across all configured phone/chat endpoints."""
        with self._lock:
            enabled = self.settings.enabled
        if not enabled and not ignore_disabled:
            return {"ok": False, "delivered_to": [], "errors": {"disabled": "Alerts are turned off."}}

        targets = self._resolve_targets()
        icon = "🚨" if level == "critical" else ("⚠️" if level == "warning" else "🛡️")
        clean_title = str(sanitize_for_log(title))[:120]
        clean_msg = str(sanitize_for_log(message))[:1000]
        text_body = f"{icon} Hermclaw SENTINEL: {clean_title}\n{clean_msg}".strip()

        delivered: list[str] = []
        errors: dict[str, str] = {}

        async def _run_with_client(client: Any) -> None:
            if targets["telegram_bot_token"] and targets["telegram_chat_id"]:
                try:
                    tg_url = f"https://api.telegram.org/bot{targets['telegram_bot_token']}/sendMessage"
                    await self._post_json(
                        client,
                        tg_url,
                        {"chat_id": targets["telegram_chat_id"], "text": text_body},
                    )
                    delivered.append("telegram")
                except Exception as exc:
                    errors["telegram"] = "Failed to deliver Telegram alert"
                    logger.warning("sentinel.alert_telegram_failed", error=type(exc).__name__)

            if targets["discord_webhook_url"]:
                try:
                    d_url = self._validate_webhook(targets["discord_webhook_url"])
                    await self._post_json(client, d_url, {"content": text_body[:1950]})
                    delivered.append("discord")
                except UnsafeURLError as exc:
                    errors["discord"] = str(exc)
                except Exception as exc:
                    errors["discord"] = "Failed to deliver Discord alert"
                    logger.warning("sentinel.alert_discord_failed", error=type(exc).__name__)

            if targets["slack_webhook_url"]:
                try:
                    s_url = self._validate_webhook(targets["slack_webhook_url"])
                    await self._post_json(client, s_url, {"text": text_body})
                    delivered.append("slack")
                except UnsafeURLError as exc:
                    errors["slack"] = str(exc)
                except Exception as exc:
                    errors["slack"] = "Failed to deliver Slack alert"
                    logger.warning("sentinel.alert_slack_failed", error=type(exc).__name__)

            if targets["custom_webhook_url"]:
                try:
                    c_url = self._validate_webhook(targets["custom_webhook_url"])
                    await self._post_json(
                        client,
                        c_url,
                        {
                            "source": "hermclaw-sentinel",
                            "level": level,
                            "title": clean_title,
                            "message": clean_msg,
                            "ts": time.time(),
                        },
                    )
                    delivered.append("custom")
                except UnsafeURLError as exc:
                    errors["custom"] = str(exc)
                except Exception as exc:
                    errors["custom"] = "Failed to deliver custom webhook alert"
                    logger.warning("sentinel.alert_webhook_failed", error=type(exc).__name__)

        if self._client_factory is not None:
            async with self._client_factory() as client:
                await _run_with_client(client)
        else:
            async with httpx.AsyncClient(timeout=6.0) as client:
                await _run_with_client(client)

        if not delivered and not errors:
            errors["none"] = "No phone/chat alert channel configured yet."

        summary = {
            "ok": bool(delivered),
            "ts": time.time(),
            "delivered_to": delivered,
            "errors": errors,
        }
        with self._lock:
            self._last_delivery = summary
        return summary
