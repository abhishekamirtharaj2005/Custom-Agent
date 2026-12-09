"""Phone & Chat Alert Notifier: sends high-priority SENTINEL alerts to Telegram, Discord, Slack, or HTTPS webhooks."""

from __future__ import annotations

import asyncio
import dataclasses
import hmac
import inspect
import os
import threading
import time
import weakref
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
    remote_control_enabled: bool = False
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
        self._gateway_ref: Optional[weakref.ref[Any]] = None
        self._spend_getter: Optional[Callable[[], Any]] = None
        self._polling_task: Optional[asyncio.Task[Any]] = None
        self._polling_stop: Optional[asyncio.Event] = None
        self._tg_offset: Optional[int] = None
        self._last_poll_error: Optional[str] = None
        self._last_poll_at: Optional[float] = None

    def attach_gateway(
        self,
        gateway: Any,
        *,
        spend_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        """Bind a weak reference to SentinelGateway and optional async/sync spend getter."""
        with self._lock:
            self._gateway_ref = weakref.ref(gateway) if gateway is not None else None
            if spend_getter is not None:
                self._spend_getter = spend_getter

    def _get_gateway(self) -> Any:
        with self._lock:
            ref = self._gateway_ref
        return ref() if ref is not None else None

    def can_receive_remote_approvals(self) -> bool:
        """True only when 2-way Telegram control & approval alerts are both enabled and configured."""
        with self._lock:
            s = dataclasses.replace(self.settings)
        if not (s.enabled and s.notify_on_approval and s.remote_control_enabled):
            return False
        targets = self._resolve_targets()
        return bool(targets["telegram_bot_token"] and targets["telegram_chat_id"])

    def update_settings(self, **kwargs: Any) -> AlertSettings:
        with self._lock:
            for field_name in (
                "enabled",
                "notify_on_block",
                "notify_on_emergency",
                "notify_on_budget",
                "notify_on_approval",
                "remote_control_enabled",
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
            poll_task = self._polling_task
            last_poll_err = self._last_poll_error
            last_poll_at = self._last_poll_at
        targets = self._resolve_targets()
        polling_active = bool(poll_task is not None and not poll_task.done())
        return {
            "enabled": bool(s.enabled),
            "notify_on_block": bool(s.notify_on_block),
            "notify_on_emergency": bool(s.notify_on_emergency),
            "notify_on_budget": bool(s.notify_on_budget),
            "notify_on_approval": bool(s.notify_on_approval),
            "remote_control_enabled": bool(s.remote_control_enabled),
            "min_risk_score": int(s.min_risk_score),
            "telegram_chat_id": targets["telegram_chat_id"] or "",
            "telegram_token_set": bool(targets["telegram_bot_token"]),
            "channels": {
                "telegram": bool(targets["telegram_bot_token"] and targets["telegram_chat_id"]),
                "discord": bool(targets["discord_webhook_url"]),
                "slack": bool(targets["slack_webhook_url"]),
                "custom": bool(targets["custom_webhook_url"]),
            },
            "remote_control_ready": bool(
                s.enabled
                and s.remote_control_enabled
                and targets["telegram_bot_token"]
                and targets["telegram_chat_id"]
            ),
            "polling_active": polling_active,
            "last_poll_error": last_poll_err,
            "last_poll_at": last_poll_at,
            "last_delivery": last,
        }

    def _should_send_for_event(self, event: dict[str, Any]) -> Optional[tuple[str, str, str]]:
        with self._lock:
            s = dataclasses.replace(self.settings)
        if not s.enabled or not isinstance(event, dict):
            return None
        if event.get("suppress_alert"):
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
            tool = str(sanitize_for_log(str(ap.get("tool_name") or "tool")))[:64]
            action = str(sanitize_for_log(str(ap.get("action") or "execute")))[:48]
            resource = str(sanitize_for_log(str(ap.get("target_resource") or "")))[:140]
            risk = ap.get("risk_score")
            ap_id = str(sanitize_for_log(str(ap.get("approval_id") or "")))[:64]
            reason = str(sanitize_for_log(str(ap.get("reason") or "Waiting for your approval")))[:240]
            lines = [f"Action: {action}" + (f" on {resource}" if resource else "")]
            if risk is not None:
                lines.append(f"Risk score: {risk}/100")
            lines.append(f"Why: {reason}")
            if ap.get("requires_pin"):
                lines.append(f"🔐 Security PIN Required — confirm via: /approve {ap_id} <PIN>")
            if ap_id:
                lines.append(f"Approval ID: {ap_id}")
                if not s.remote_control_enabled:
                    lines.append("Tip: Turn on 2-Way Phone Control in Cyberdeck to approve/deny from Telegram.")
            return ("warning", f"Approval Needed: {tool}", "\n".join(lines))

        return None

    def _build_telegram_reply_markup(self, event: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        """Attach 1-tap Telegram inline keyboard buttons when 2-way remote control is ON."""
        if not isinstance(event, dict):
            return None
        with self._lock:
            remote_on = bool(self.settings.remote_control_enabled)
        if not remote_on:
            return None

        ev_type = str(event.get("type") or "")
        if ev_type == "approval_required":
            ap = event.get("approval") if isinstance(event.get("approval"), dict) else event
            ap_id = str(ap.get("approval_id") or "").strip()
            if ap_id and len(ap_id) <= 50:
                if ap.get("requires_pin"):
                    return {
                        "inline_keyboard": [
                            [
                                {"text": "✕ Deny", "callback_data": f"ap:deny:{ap_id}"},
                                {"text": "📊 Status", "callback_data": "cmd:status"},
                            ]
                        ]
                    }
                return {
                    "inline_keyboard": [
                        [
                            {"text": "✅ Allow Once", "callback_data": f"ap:once:{ap_id}"},
                            {"text": "🔁 Allow Task", "callback_data": f"ap:task:{ap_id}"},
                        ],
                        [
                            {"text": "✕ Deny", "callback_data": f"ap:deny:{ap_id}"},
                            {"text": "📊 Status", "callback_data": "cmd:status"},
                        ],
                    ]
                }
        elif ev_type == "tool_blocked":
            return {
                "inline_keyboard": [
                    [
                        {"text": "🛡️ Pause Tools", "callback_data": "emg:contain"},
                        {"text": "⛔ Kill Switch", "callback_data": "emg:kill"},
                        {"text": "📊 Status", "callback_data": "cmd:status"},
                    ]
                ]
            }
        elif ev_type == "emergency_state":
            emg = event.get("emergency") if isinstance(event.get("emergency"), dict) else event
            mode = str(emg.get("mode") or "").lower()
            if mode in ("contained", "containment", "kill_switch"):
                return {
                    "inline_keyboard": [
                        [
                            {"text": "🔓 Resume Normal", "callback_data": "emg:resume"},
                            {"text": "📊 Status", "callback_data": "cmd:status"},
                        ]
                    ]
                }
            return {"inline_keyboard": [[{"text": "📊 Status", "callback_data": "cmd:status"}]]}
        elif ev_type == "budget_alert":
            return {
                "inline_keyboard": [
                    [
                        {"text": "💰 Budget", "callback_data": "cmd:budget"},
                        {"text": "⛔ Kill Switch", "callback_data": "emg:kill"},
                    ]
                ]
            }
        return None

    def dispatch_event(self, event: dict[str, Any]) -> bool:
        """Schedule async alert delivery for matching SENTINEL events when loop is active."""
        matched = self._should_send_for_event(event)
        if matched is None:
            return False
        level, title, body = matched
        ap_id = ""
        if str(event.get("type") or "") == "approval_required":
            ap = event.get("approval") if isinstance(event.get("approval"), dict) else event
            ap_id = str(ap.get("approval_id") or "")
        dedupe_key = f"{level}:{title}:{ap_id or body[:80]}"
        now = time.time()
        with self._lock:
            last_ts = self._recent_sent.get(dedupe_key)
            if last_ts is not None and (now - last_ts) < self._cooldown_seconds:
                return False
            self._recent_sent[dedupe_key] = now
            if len(self._recent_sent) > 100:
                cutoff = now - max(self._cooldown_seconds, 60.0)
                self._recent_sent = {k: v for k, v in self._recent_sent.items() if v >= cutoff}

        markup = self._build_telegram_reply_markup(event)
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.send_alert(title=title, message=body, level=level, reply_markup=markup))
            return True
        except RuntimeError:
            return False

    async def send_test_alert(self) -> dict[str, Any]:
        """Deliver an explicit test alert across all configured channels."""
        with self._lock:
            remote_on = bool(self.settings.remote_control_enabled)
        extra = (
            "\n2-Way Phone Control is ON — reply /status, /pending, /budget, or /help."
            if remote_on
            else ""
        )
        return await self.send_alert(
            title="Test Alert Connected",
            message=(
                "Hermclaw SENTINEL phone/chat alerts are working! "
                "High-risk blocks, spending alerts, and emergency pauses can notify you here." + extra
            ),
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
        reply_markup: Optional[dict[str, Any]] = None,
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
                    from hermclaw.body.channels.telegram_network import (
                        chunk_telegram_message,
                        normalize_telegram_chat_id,
                    )

                    tg_url = f"https://api.telegram.org/bot{targets['telegram_bot_token']}/sendMessage"
                    tg_chat_id = normalize_telegram_chat_id(targets["telegram_chat_id"])
                    chunks = chunk_telegram_message(text_body, max_len=4096)
                    for idx, chunk in enumerate(chunks):
                        tg_payload: dict[str, Any] = {
                            "chat_id": tg_chat_id,
                            "text": chunk,
                        }
                        if reply_markup and idx == len(chunks) - 1:
                            tg_payload["reply_markup"] = reply_markup
                        await self._post_json(client, tg_url, tg_payload)
                    delivered.append("telegram")
                except Exception as exc:
                    err_detail = f"{type(exc).__name__}"
                    resp_obj = getattr(exc, "response", None)
                    if resp_obj is not None:
                        try:
                            j = resp_obj.json()
                            if isinstance(j, dict) and j.get("description"):
                                err_detail = str(sanitize_for_log(str(j["description"])))[:140]
                        except Exception:
                            err_detail = f"HTTP {getattr(resp_obj, 'status_code', '?')}"
                    errors["telegram"] = f"Telegram delivery failed ({err_detail})"
                    logger.warning("sentinel.alert_telegram_failed", error=type(exc).__name__)

            if targets["discord_webhook_url"]:
                try:
                    d_url = self._validate_webhook(targets["discord_webhook_url"])
                    d_color = 0xEF4444 if level == "critical" else (0xF59E0B if level == "warning" else 0x38BDF8)
                    await self._post_json(
                        client,
                        d_url,
                        {
                            "content": text_body[:1950],
                            "embeds": [
                                {
                                    "title": f"{icon} {clean_title}"[:240],
                                    "description": clean_msg[:1800],
                                    "color": d_color,
                                }
                            ],
                        },
                    )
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
        elif targets["telegram_bot_token"] and targets["telegram_chat_id"]:
            from hermclaw.body.channels.telegram_network import build_telegram_httpx_async_client

            async with await build_telegram_httpx_async_client(timeout=25.0) as client:
                await _run_with_client(client)
        else:
            async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=15.0)) as client:
                await _run_with_client(client)

        if not delivered and not errors:
            if targets["telegram_bot_token"] and not targets["telegram_chat_id"]:
                errors["telegram"] = (
                    "Telegram bot token is saved, but Telegram Chat ID is empty. "
                    "Send /start to your bot in Telegram and click 'Verify Bot & Detect Chat ID'."
                )
            else:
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

    # ------------------------------------------------------------------
    # 2-Way Phone Remote Control (Telegram Interactive Commands & 1-Tap)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_authorized_telegram_chat(candidate_chat_id: Any, configured_chat_id: Optional[str]) -> bool:
        expected = str(configured_chat_id or "").strip()
        actual = str(candidate_chat_id if candidate_chat_id is not None else "").strip()
        if not expected or not actual:
            return False
        return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))

    async def _tg_api_call(
        self,
        bot_token: str,
        method: str,
        payload: dict[str, Any],
        *,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        url = f"https://api.telegram.org/bot{bot_token}/{method}"

        async def _do(client: Any) -> dict[str, Any]:
            resp = await client.post(url, json=payload)
            status = getattr(resp, "status_code", 200)
            data: Any = None
            if callable(getattr(resp, "json", None)):
                try:
                    data = resp.json()
                except Exception:
                    data = None
            if status == 409:
                return {"ok": False, "error_code": 409, "description": "Telegram getUpdates conflict"}
            if hasattr(resp, "raise_for_status") and status >= 400:
                resp.raise_for_status()
            return data if isinstance(data, dict) else {"ok": True, "result": data}

        if self._client_factory is not None:
            async with self._client_factory() as client:
                return await _do(client)
        from hermclaw.body.channels.telegram_network import build_telegram_httpx_async_client

        t_val = max(25.0, float(timeout))
        async with await build_telegram_httpx_async_client(timeout=t_val) as client:
            return await _do(client)

    async def verify_and_detect_telegram(
        self,
        *,
        bot_token_override: Optional[str] = None,
    ) -> dict[str, Any]:
        """Verify Telegram Bot Token live via getMe and auto-detect recent Chat ID via getUpdates."""
        targets = self._resolve_targets()
        token = str(bot_token_override or targets["telegram_bot_token"] or "").strip()
        if not token:
            return {
                "ok": False,
                "error": "No Telegram Bot Token found. Paste your BotFather token first.",
            }
        try:
            me_res = await self._tg_api_call(token, "getMe", {})
        except Exception as exc:
            err_msg = f"Could not reach Telegram ({type(exc).__name__})"
            resp_obj = getattr(exc, "response", None)
            if resp_obj is not None and getattr(resp_obj, "status_code", None) == 401:
                err_msg = "Invalid Telegram Bot Token (401 Unauthorized — check your BotFather token)."
            return {"ok": False, "error": err_msg}

        if not me_res.get("ok"):
            return {
                "ok": False,
                "error": str(sanitize_for_log(str(me_res.get("description") or "Telegram getMe failed")))[:180],
            }
        bot_info = me_res.get("result") or {}
        bot_username = str(bot_info.get("username") or "").strip()

        webhook_url = ""
        try:
            wh_res = await self._tg_api_call(token, "getWebhookInfo", {})
            if wh_res.get("ok"):
                webhook_url = str((wh_res.get("result") or {}).get("url") or "").strip()
        except Exception:
            pass

        detected_chat_id: Optional[str] = None
        detected_sender = ""
        conflict = False
        if not webhook_url:
            try:
                upd_res = await self._tg_api_call(
                    token,
                    "getUpdates",
                    {"limit": 20, "timeout": 0, "allowed_updates": ["message", "callback_query"]},
                )
                if upd_res.get("error_code") == 409:
                    conflict = True
                elif upd_res.get("ok"):
                    for upd in reversed(upd_res.get("result") or []):
                        if not isinstance(upd, dict):
                            continue
                        msg = upd.get("message") or (upd.get("callback_query") or {}).get("message") or {}
                        chat = msg.get("chat") or {}
                        cid = chat.get("id")
                        if cid is not None:
                            detected_chat_id = str(cid)
                            detected_sender = str(chat.get("username") or chat.get("first_name") or "").strip()
                            break
            except Exception:
                pass

        configured_chat = str(targets["telegram_chat_id"] or "").strip()
        effective_chat = configured_chat or (detected_chat_id or "")
        if conflict:
            note = (
                f"Bot @{bot_username} token is valid, but another Telegram poller (for example `hermclaw serve` "
                "or another bot process) is currently using this same bot token (HTTP 409 Conflict)."
            )
        elif webhook_url:
            note = (
                f"Bot @{bot_username} token is valid, but a Telegram webhook is active ({webhook_url}), "
                "so polling updates cannot be received until the webhook is cleared."
            )
        elif detected_chat_id:
            who = f" (@{detected_sender})" if detected_sender else ""
            note = f"Connected to @{bot_username}! Detected your Chat ID: {detected_chat_id}{who}."
        elif configured_chat:
            note = f"Connected to @{bot_username}! Using saved Chat ID: {configured_chat}."
        else:
            note = (
                f"Bot @{bot_username} token works! Next: open @{bot_username} in Telegram, tap Start (/start), "
                "then click Verify Bot & Detect Chat ID again to auto-fill your Chat ID."
            )

        return {
            "ok": True,
            "bot_username": bot_username,
            "configured_chat_id": configured_chat,
            "detected_chat_id": detected_chat_id,
            "detected_sender": detected_sender,
            "effective_chat_id": effective_chat,
            "webhook_url": webhook_url,
            "conflict": conflict,
            "message": note,
        }

    async def _get_spend_summary(self, gateway: Any) -> Optional[dict[str, Any]]:
        with self._lock:
            getter = self._spend_getter
        if getter is not None:
            try:
                res = getter()
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, dict):
                    return res
            except Exception as exc:
                logger.warning("sentinel.phone_spend_getter_failed", error=type(exc).__name__)
        if gateway is not None and getattr(gateway, "budget_guard", None) is not None:
            return {"config": gateway.budget_guard.get_config_dict(), "spend": {}}
        return None

    async def _format_status_text(self, gateway: Any) -> str:
        if gateway is None:
            return "🛡️ Hermclaw SENTINEL is waiting for agent activity."
        emg = gateway.emergency_controller.get_state() if gateway.emergency_controller else {}
        mode = str(emg.get("mode") or "normal")
        mode_label = {
            "normal": "🟢 Normal (Protected)",
            "contained": "🟡 Contained (Tools paused)",
            "containment": "🟡 Contained (Tools paused)",
            "kill_switch": "⛔ Kill Switch Active",
        }.get(mode, mode)
        pending = gateway.store.list_approvals(status="pending", limit=20)
        locks = gateway.store.list_intent_locks(active_only=True, limit=50)
        lines = [
            "🛡️ Hermclaw SENTINEL Status",
            f"Mode: {mode_label}",
            f"Approval gate: {gateway.approval_gate_mode}",
            f"Pending approvals: {len(pending)}",
            f"Active task locks: {len(locks)}",
        ]
        budget = await self._get_spend_summary(gateway)
        if budget:
            sp = budget.get("spend") or {}
            cfg = budget.get("config") or {}
            if "today_usd" in sp or "month_usd" in sp:
                daily_lim = cfg.get("daily_limit_usd")
                lim_txt = f" / ${daily_lim:.2f}" if daily_lim else ""
                lines.append(
                    f"AI Spend: ${float(sp.get('today_usd', 0.0)):.3f} today{lim_txt} | "
                    f"${float(sp.get('month_usd', 0.0)):.3f} month"
                )
        return "\n".join(lines)

    async def _format_budget_text(self, gateway: Any) -> str:
        budget = await self._get_spend_summary(gateway)
        if not budget:
            return "💰 Budget tracking data is not available yet."
        sp = budget.get("spend") or {}
        cfg = budget.get("config") or {}
        banner = str(sanitize_for_log(str(budget.get("banner_message") or "")))[:200]
        daily_lim = cfg.get("daily_limit_usd")
        monthly_lim = cfg.get("monthly_limit_usd")
        lines = ["💰 Hermclaw AI Spending & Caps"]
        if sp:
            lines.append(
                f"Today: ${float(sp.get('today_usd', 0.0)):.4f}"
                + (f" (cap ${daily_lim:.2f})" if daily_lim else " (no daily cap)")
            )
            lines.append(
                f"Month: ${float(sp.get('month_usd', 0.0)):.4f}"
                + (f" (cap ${monthly_lim:.2f})" if monthly_lim else " (no monthly cap)")
            )
        else:
            lines.append(
                f"Daily cap: {'$' + f'{daily_lim:.2f}' if daily_lim else 'None'} | "
                f"Monthly cap: {'$' + f'{monthly_lim:.2f}' if monthly_lim else 'None'}"
            )
        if banner:
            lines.append(banner)
        return "\n".join(lines)

    def _emit_gateway_ui_event(self, gateway: Any, payload: dict[str, Any]) -> None:
        if gateway is None:
            return
        if callable(getattr(gateway, "_emit_event", None)):
            gateway._emit_event(payload)
        elif callable(getattr(gateway, "event_listener", None)):
            gateway.event_listener(payload)

    def _resolve_remote_approval(
        self,
        gateway: Any,
        raw_id: str,
        *,
        approved: bool,
        decided_by: str,
        scope: str = "once",
        pin: Optional[str] = None,
    ) -> tuple[bool, str, Optional[str]]:
        if gateway is None:
            return (False, "SENTINEL gateway is not attached.", None)
        clean_id = str(raw_id or "").strip()
        if not clean_id:
            return (False, "Please provide an approval ID.", None)
        reqs = gateway.store.list_approvals(status=None, limit=500)
        target = next((r for r in reqs if r.approval_id == clean_id), None)
        if target is None and len(clean_id) >= 4:
            matches = [r for r in reqs if r.status == "pending" and r.approval_id.startswith(clean_id)]
            if len(matches) == 1:
                target = matches[0]
            elif len(matches) > 1:
                return (False, f"Multiple pending approvals start with '{clean_id}'. Use the full ID.", None)
        if target is None:
            return (False, f"Approval '{sanitize_for_log(clean_id)}' was not found.", None)
        if target.status != "pending":
            return (
                False,
                f"Approval {target.approval_id} is already {target.status} (by {target.decided_by or 'system'}).",
                target.approval_id,
            )
        clean_scope = scope if scope in ("once", "task", "always") else "once"
        if approved and getattr(target, "requires_pin", False) and hasattr(gateway, "verify_and_resolve_approval"):
            ok, vmsg = gateway.verify_and_resolve_approval(
                target.approval_id,
                approved=True,
                pin=pin,
                decided_by=decided_by,
                scope=clean_scope,
                allow_set_new_pin=False,
            )
            if not ok:
                return (False, f"🔐 {vmsg}\nUse: /approve {target.approval_id} <PIN>", target.approval_id)
        else:
            ok = gateway.resolve_approval(
                target.approval_id,
                approved=approved,
                decided_by=decided_by,
                scope=clean_scope,
            )
            if not ok:
                return (False, f"Could not resolve approval {target.approval_id}.", target.approval_id)
        self._emit_gateway_ui_event(
            gateway,
            {
                "type": "approval_resolved",
                "approval_id": target.approval_id,
                "approved": approved,
                "scope": clean_scope,
                "decided_by": decided_by,
                "suppress_alert": True,
            },
        )
        tool = sanitize_for_log(target.tool_name)
        if approved:
            label = "allowed for this task" if clean_scope == "task" else "allowed once"
            return (True, f"✅ Approved ({label}): {tool} [{target.approval_id}]", target.approval_id)
        return (True, f"✕ Denied: {tool} [{target.approval_id}]", target.approval_id)

    def _trigger_remote_emergency(self, gateway: Any, action: str, *, actor: str) -> tuple[bool, str]:
        if gateway is None or getattr(gateway, "emergency_controller", None) is None:
            return (False, "Emergency controller is not attached.")
        emg = gateway.emergency_controller
        if action == "kill":
            state = emg.activate_kill_switch(
                reason="Activated via 2-way Telegram remote control",
                triggered_by=actor,
            )
            msg = "⛔ Kill Switch ACTIVATED via phone. Tools stopped & active sessions halted."
        elif action == "contain":
            state = emg.contain(
                reason="Activated via 2-way Telegram remote control",
                triggered_by=actor,
            )
            msg = "🛡️ Containment Mode ACTIVATED via phone. Write/shell/network tools paused."
        elif action == "resume":
            state = emg.resume(
                authorized_by=actor,
                reason="Resumed via 2-way Telegram remote control",
                restore_network=True,
            )
            if getattr(gateway, "behavior_detector", None) is not None:
                gateway.behavior_detector.clear_windows()
            msg = "🔓 Normal operations RESUMED via phone."
        else:
            return (False, "Unknown emergency action.")
        gateway.bump_policy_epoch()
        self._emit_gateway_ui_event(
            gateway,
            {"type": "emergency_state", "emergency": state, "suppress_alert": True},
        )
        return (True, msg)

    @staticmethod
    def _help_text() -> str:
        return (
            "📱 Hermclaw 2-Way Phone Commands:\n"
            "/status — Show SENTINEL mode, pending approvals & today's AI spend\n"
            "/pending — List pending approvals with 1-tap Allow/Deny buttons\n"
            "/approve <id> [once|task] — Approve a pending request\n"
            "/deny <id> — Deny a pending request\n"
            "/budget — Show daily/monthly spending & limits\n"
            "/contain — Pause write/shell/network tools (safe freeze)\n"
            "/kill — Emergency Kill Switch (stop active tasks)\n"
            "/resume — Resume normal protected operations\n"
            "/help — Show this command list"
        )

    async def handle_telegram_update(self, update: dict[str, Any]) -> dict[str, Any]:
        """Process one incoming Telegram Bot API update securely (constant-time chat_id check)."""
        if not isinstance(update, dict):
            return {"ok": False, "reason": "invalid_update"}
        with self._lock:
            enabled = bool(self.settings.enabled and self.settings.remote_control_enabled)
        if not enabled:
            return {"ok": False, "reason": "remote_control_disabled"}

        targets = self._resolve_targets()
        bot_token = targets["telegram_bot_token"]
        configured_chat_id = targets["telegram_chat_id"]
        if not bot_token or not configured_chat_id:
            return {"ok": False, "reason": "telegram_not_configured"}

        gateway = self._get_gateway()
        actor = f"telegram:{configured_chat_id}"

        # 1. Inline keyboard button callback (1-tap phone decision)
        if isinstance(update.get("callback_query"), dict):
            cb = update["callback_query"]
            cb_id = str(cb.get("id") or "")
            data = str(cb.get("data") or "").strip()
            msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
            chat_id = (msg.get("chat") or {}).get("id")
            if chat_id is None:
                chat_id = (cb.get("from") or {}).get("id")
            msg_id = msg.get("message_id")

            if not self._is_authorized_telegram_chat(chat_id, configured_chat_id):
                logger.warning("sentinel.telegram_unauthorized_callback")
                if cb_id:
                    try:
                        await self._tg_api_call(
                            bot_token,
                            "answerCallbackQuery",
                            {"callback_query_id": cb_id, "text": "Unauthorized chat ID."},
                        )
                    except Exception:
                        pass
                return {"ok": False, "reason": "unauthorized"}

            reply_text = "Done."
            clear_buttons = False
            action_ok = True

            if data.startswith("ap:"):
                parts = data.split(":", 2)
                if len(parts) == 3:
                    op, ap_id = parts[1], parts[2]
                    if op in ("once", "task", "always"):
                        action_ok, reply_text, _ = self._resolve_remote_approval(
                            gateway, ap_id, approved=True, decided_by=actor, scope=op
                        )
                        clear_buttons = True
                    elif op == "deny":
                        action_ok, reply_text, _ = self._resolve_remote_approval(
                            gateway, ap_id, approved=False, decided_by=actor, scope="once"
                        )
                        clear_buttons = True
                    else:
                        action_ok, reply_text = False, "Unsupported approval action."
                else:
                    action_ok, reply_text = False, "Malformed approval callback."
            elif data.startswith("emg:"):
                emg_op = data.split(":", 1)[1]
                action_ok, reply_text = self._trigger_remote_emergency(gateway, emg_op, actor=actor)
                clear_buttons = action_ok
            elif data == "cmd:status":
                reply_text = await self._format_status_text(gateway)
            elif data == "cmd:budget":
                reply_text = await self._format_budget_text(gateway)
            else:
                action_ok, reply_text = False, "Unknown button action."

            if cb_id:
                try:
                    await self._tg_api_call(
                        bot_token,
                        "answerCallbackQuery",
                        {"callback_query_id": cb_id, "text": reply_text[:180]},
                    )
                except Exception:
                    pass
            if clear_buttons and msg_id is not None:
                try:
                    await self._tg_api_call(
                        bot_token,
                        "editMessageReplyMarkup",
                        {
                            "chat_id": configured_chat_id,
                            "message_id": msg_id,
                            "reply_markup": {"inline_keyboard": []},
                        },
                    )
                except Exception:
                    pass
            try:
                await self._tg_api_call(
                    bot_token,
                    "sendMessage",
                    {"chat_id": configured_chat_id, "text": reply_text[:3500]},
                )
            except Exception as exc:
                logger.warning("sentinel.telegram_reply_failed", error=type(exc).__name__)
            return {"ok": action_ok, "kind": "callback_query", "action": data, "reply": reply_text}

        # 2. Text command (/status, /pending, /approve, /deny, /kill, /contain, /resume, /budget)
        if isinstance(update.get("message"), dict):
            msg = update["message"]
            chat_id = (msg.get("chat") or {}).get("id")
            if not self._is_authorized_telegram_chat(chat_id, configured_chat_id):
                logger.warning("sentinel.telegram_unauthorized_message")
                return {"ok": False, "reason": "unauthorized"}

            text = str(msg.get("text") or "").strip()
            if not text.startswith("/"):
                return {"ok": True, "ignored": "non_command"}

            tokens = text.split()
            raw_cmd = tokens[0].lower().split("@", 1)[0]
            arg1 = tokens[1] if len(tokens) > 1 else ""
            arg2 = tokens[2] if len(tokens) > 2 else ""
            arg3 = tokens[3] if len(tokens) > 3 else ""

            reply_text = ""
            extra_cards: list[tuple[str, dict[str, Any]]] = []
            cmd_ok = True

            if raw_cmd in ("/start", "/help"):
                reply_text = self._help_text()
            elif raw_cmd == "/status":
                reply_text = await self._format_status_text(gateway)
            elif raw_cmd == "/budget":
                reply_text = await self._format_budget_text(gateway)
            elif raw_cmd == "/pending":
                if gateway is None:
                    reply_text = "No SENTINEL session is active yet."
                else:
                    pending = gateway.store.list_approvals(status="pending", limit=5)
                    if not pending:
                        reply_text = "✅ No pending approvals right now."
                    else:
                        reply_text = f"⏳ {len(pending)} pending approval(s):"
                        for r in pending:
                            ap_id = r.approval_id
                            card = (
                                f"🔐 {sanitize_for_log(r.tool_name)} ({sanitize_for_log(r.action)})\n"
                                f"Target: {sanitize_for_log(r.target_resource or '-')}\n"
                                f"Risk: {r.risk_score}/100 | ID: {ap_id}"
                            )
                            markup = {
                                "inline_keyboard": [
                                    [
                                        {"text": "✅ Allow Once", "callback_data": f"ap:once:{ap_id}"},
                                        {"text": "🔁 Allow Task", "callback_data": f"ap:task:{ap_id}"},
                                    ],
                                    [
                                        {"text": "✕ Deny", "callback_data": f"ap:deny:{ap_id}"},
                                    ],
                                ]
                            }
                            extra_cards.append((card, markup))
            elif raw_cmd == "/approve":
                low2 = arg2.lower()
                low3 = arg3.lower()
                if low2 in ("once", "task", "always"):
                    scope = low2
                    pin_arg = arg3 or None
                else:
                    pin_arg = arg2 or None
                    scope = low3 if low3 in ("once", "task", "always") else "once"
                cmd_ok, reply_text, _ = self._resolve_remote_approval(
                    gateway, arg1, approved=True, decided_by=actor, scope=scope, pin=pin_arg
                )
            elif raw_cmd == "/deny":
                cmd_ok, reply_text, _ = self._resolve_remote_approval(
                    gateway, arg1, approved=False, decided_by=actor, scope="once"
                )
            elif raw_cmd == "/kill":
                cmd_ok, reply_text = self._trigger_remote_emergency(gateway, "kill", actor=actor)
            elif raw_cmd == "/contain":
                cmd_ok, reply_text = self._trigger_remote_emergency(gateway, "contain", actor=actor)
            elif raw_cmd == "/resume":
                cmd_ok, reply_text = self._trigger_remote_emergency(gateway, "resume", actor=actor)
            else:
                reply_text = f"Unknown command '{sanitize_for_log(raw_cmd)}'.\n\n{self._help_text()}"

            try:
                await self._tg_api_call(
                    bot_token,
                    "sendMessage",
                    {"chat_id": configured_chat_id, "text": reply_text[:3500]},
                )
                for card_txt, card_markup in extra_cards:
                    await self._tg_api_call(
                        bot_token,
                        "sendMessage",
                        {
                            "chat_id": configured_chat_id,
                            "text": card_txt[:3500],
                            "reply_markup": card_markup,
                        },
                    )
            except Exception as exc:
                logger.warning("sentinel.telegram_command_reply_failed", error=type(exc).__name__)
            return {"ok": cmd_ok, "kind": "command", "command": raw_cmd, "reply": reply_text}

        return {"ok": True, "ignored": "unsupported_update"}

    async def poll_telegram_once(self, *, timeout: int = 0) -> dict[str, Any]:
        """Fetch and handle pending Telegram updates once."""
        with self._lock:
            enabled = bool(self.settings.enabled and self.settings.remote_control_enabled)
            offset = self._tg_offset
        if not enabled:
            return {"ok": False, "processed": 0, "reason": "remote_control_disabled"}

        targets = self._resolve_targets()
        bot_token = targets["telegram_bot_token"]
        chat_id = targets["telegram_chat_id"]
        if not bot_token or not chat_id:
            return {"ok": False, "processed": 0, "reason": "telegram_not_configured"}

        req_payload: dict[str, Any] = {
            "timeout": max(0, int(timeout)),
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            req_payload["offset"] = offset

        try:
            resp = await self._tg_api_call(
                bot_token,
                "getUpdates",
                req_payload,
                timeout=float(max(10, timeout + 8)),
            )
        except Exception as exc:
            err = f"Telegram poll failed ({type(exc).__name__})"
            with self._lock:
                self._last_poll_error = err
            return {"ok": False, "processed": 0, "error": err}

        if not resp.get("ok"):
            err_code = resp.get("error_code")
            desc = "Another Telegram poller is already using this bot token." if err_code == 409 else str(
                sanitize_for_log(str(resp.get("description") or "Telegram API error"))
            )[:180]
            with self._lock:
                self._last_poll_error = desc
            return {"ok": False, "processed": 0, "error_code": err_code, "error": desc}

        updates = resp.get("result") or []
        results: list[dict[str, Any]] = []
        max_uid: Optional[int] = None
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            uid = upd.get("update_id")
            if isinstance(uid, int):
                max_uid = uid if max_uid is None else max(max_uid, uid)
            results.append(await self.handle_telegram_update(upd))

        with self._lock:
            if max_uid is not None:
                self._tg_offset = max_uid + 1
            self._last_poll_error = None
            self._last_poll_at = time.time()

        return {"ok": True, "processed": len(results), "results": results}

    async def _polling_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            res = await self.poll_telegram_once(timeout=20)
            if stop_event.is_set():
                break
            backoff = 30.0 if res.get("error_code") == 409 else (5.0 if not res.get("ok") else 0.4)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                continue

    def start_polling(self) -> bool:
        """Start the background Telegram 2-way poller if enabled & configured."""
        with self._lock:
            enabled = bool(self.settings.enabled and self.settings.remote_control_enabled)
            existing = self._polling_task
        if not enabled:
            return False
        targets = self._resolve_targets()
        if not (targets["telegram_bot_token"] and targets["telegram_chat_id"]):
            return False
        if existing is not None and not existing.done():
            return True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        stop_ev = asyncio.Event()
        with self._lock:
            self._polling_stop = stop_ev
            self._polling_task = loop.create_task(self._polling_loop(stop_ev), name="sentinel-telegram-poller")
        return True

    async def stop_polling(self) -> None:
        """Stop any active background Telegram poller cleanly."""
        with self._lock:
            task = self._polling_task
            stop_ev = self._polling_stop
            self._polling_task = None
            self._polling_stop = None
        if stop_ev is not None:
            stop_ev.set()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    async def sync_polling(self, *, active: bool = True) -> bool:
        """Start or stop background Telegram polling to match current settings and server lifecycle."""
        if not active:
            await self.stop_polling()
            return False
        with self._lock:
            should_run = bool(self.settings.enabled and self.settings.remote_control_enabled)
        targets = self._resolve_targets()
        if should_run and targets["telegram_bot_token"] and targets["telegram_chat_id"]:
            return self.start_polling()
        await self.stop_polling()
        return False
