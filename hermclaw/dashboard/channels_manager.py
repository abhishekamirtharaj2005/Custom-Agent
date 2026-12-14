"""Dashboard Channels & Messaging Connectors Manager.

Lets operators configure, test, connect, and monitor Hermclaw messaging channels
(Telegram, WhatsApp, Discord, Slack, Teams, Signal, Matrix, Google Chat, Feishu,
Mattermost, Twilio, Webhook) directly from the Web Dashboard without hand-editing YAML.
"""

from __future__ import annotations

import asyncio
import importlib
import os
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Optional
import uuid

import httpx
import structlog

from hermclaw.body.channels import OutgoingMessage, build_enabled_channels
from hermclaw.config import ChannelsConfig, HermclawConfig, hermclaw_home
from hermclaw.sentinel.alerts import _read_env_fallback

logger = structlog.get_logger(__name__)

# UI metadata for every messaging connector declared on ChannelsConfig
CHANNEL_SPECS: list[dict[str, Any]] = [
    {
        "id": "telegram",
        "name": "Telegram",
        "icon": "✈️",
        "category": "popular",
        "description": "Chat with Hermclaw from Telegram DMs via your @BotFather bot token.",
        "pkg_check": "telegram",
        "install_hint": "pip install hermclaw[telegram]",
        "secrets": [
            {"key": "bot_token", "env_attr": "bot_token_env", "label": "Bot Token (@BotFather)", "placeholder": "123456789:AA...", "is_secret": True, "required": True},
        ],
        "options": [
            {"key": "mode", "label": "Mode", "type": "select", "choices": ["polling", "webhook"], "default": "polling"},
            {"key": "webhook_url", "label": "Webhook URL (only for webhook mode)", "type": "text", "placeholder": "https://..."},
        ],
        "setup_steps": [
            "Open Telegram, search for @BotFather, and send /newbot.",
            "Pick a bot name and username ending in 'bot' (e.g. my_hermclaw_bot).",
            "Copy the Bot Token (looks like 123456789:AA...) and paste it below.",
            "Keep Mode = polling for local computer use (no public URL required).",
            "Click 🧪 Test Bot or 🔌 Save & Connect, then open your bot in Telegram and tap Start (/start).",
        ],
        "setup_note": "If you use SENTINEL 2-Way Phone Control on the same bot token, turn off 2-Way Control (or create a second bot) because Telegram allows one polling connection per bot token. One-way alerts work together cleanly.",
    },
    {
        "id": "whatsapp",
        "name": "WhatsApp",
        "icon": "💬",
        "category": "popular",
        "description": "Link your WhatsApp account by scanning a QR code in WhatsApp → Linked Devices.",
        "pkg_check": "whatsapp_sidecar",
        "install_hint": "Run npm install inside hermclaw/body/channels/whatsapp_sidecar",
        "secrets": [],
        "options": [
            {"key": "sidecar_command", "label": "Custom Sidecar Command (optional)", "type": "text", "placeholder": "Leave blank for default node sidecar"},
        ],
        "setup_steps": [
            "Make sure Node.js 18+ is installed on your PC.",
            "If prompted above, click 📦 Install Sidecar once to install the Baileys WhatsApp bridge.",
            "Click 🔌 Save & Connect (leave Custom Sidecar Command blank).",
            "Open WhatsApp on your phone → Settings → Linked Devices → Link a Device.",
            "Scan the QR code once connected — session auth stays saved privately in ~/.hermclaw/whatsapp_auth.",
        ],
        "setup_note": "Runs via Hermclaw's local Node.js Baileys bridge; your WhatsApp credentials never leave your machine.",
    },
    {
        "id": "discord",
        "name": "Discord",
        "icon": "🎮",
        "category": "popular",
        "description": "Connect a Discord Bot from the Discord Developer Portal.",
        "pkg_check": "discord",
        "install_hint": "pip install hermclaw[discord]",
        "secrets": [
            {"key": "bot_token", "env_attr": "bot_token_env", "label": "Discord Bot Token", "placeholder": "MT...", "is_secret": True, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Open Discord Developer Portal (discord.com/developers/applications) and click New Application.",
            "Go to Bot → Reset Token, copy the token, and paste it below.",
            "Scroll down on the Bot page and turn ON 'Message Content Intent' (required so Hermclaw can read messages).",
            "Go to OAuth2 → URL Generator, pick 'bot' scope + Send Messages & Read Message History, and invite the bot to your server.",
            "Click 🔌 Save & Connect below and message your bot in a server channel or DM.",
        ],
        "setup_note": "Do not forget to enable Message Content Intent in the Discord Developer Portal.",
    },
    {
        "id": "slack",
        "name": "Slack",
        "icon": "💼",
        "category": "popular",
        "description": "Connect a Slack App in local Socket Mode (no public URL needed).",
        "pkg_check": "slack_bolt",
        "install_hint": "pip install hermclaw[slack]",
        "secrets": [
            {"key": "bot_token", "env_attr": "bot_token_env", "label": "Bot User OAuth Token (xoxb-...)", "placeholder": "xoxb-...", "is_secret": True, "required": True},
            {"key": "app_token", "env_attr": "app_token_env", "label": "App-Level Socket Token (xapp-...)", "placeholder": "xapp-...", "is_secret": True, "required": True},
        ],
        "options": [
            {"key": "socket_mode", "label": "Socket Mode", "type": "bool", "default": True},
        ],
        "setup_steps": [
            "Open api.slack.com/apps → Create New App → From scratch.",
            "Open Socket Mode → enable it, create an App-Level Token (xapp-...) with scope connections:write.",
            "Open OAuth & Permissions → add Bot Scopes: chat:write, im:history, channels:history, app_mentions:read.",
            "Click Install to Workspace and copy your Bot User OAuth Token (xoxb-...).",
            "Open Event Subscriptions → turn ON and subscribe to message.im and app_mention, then click 🔌 Save & Connect.",
        ],
        "setup_note": "Socket Mode connects outbound over WebSocket so you do not need ngrok or a public HTTPS domain.",
    },
    {
        "id": "teams",
        "name": "Microsoft Teams",
        "icon": "🟦",
        "category": "more",
        "description": "Connect Microsoft Teams incoming webhook & notifications.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "webhook_url", "env_attr": "webhook_url_env", "label": "Teams Webhook URL", "placeholder": "https://...", "is_secret": True, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Open your Microsoft Teams channel → Workflows / Connectors → 'Post to a channel when a webhook request is received'.",
            "Copy the generated HTTPS webhook URL and paste it below.",
            "Click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "signal",
        "name": "Signal",
        "icon": "🔐",
        "category": "more",
        "description": "Connect to a local or hosted signal-cli REST bridge.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "api_url", "env_attr": "api_url_env", "label": "Signal REST API URL", "placeholder": "http://localhost:8080", "is_secret": False, "required": True},
            {"key": "number", "env_attr": "number_env", "label": "Phone Number (+E.164)", "placeholder": "+15551234567", "is_secret": False, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Run bbernhard/signal-cli-rest-api locally (e.g. Docker on http://localhost:8080) and register/link your phone number.",
            "Enter the REST API URL and registered +E.164 phone number below.",
            "Click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "matrix",
        "name": "Matrix / Element",
        "icon": "🕸️",
        "category": "more",
        "description": "Connect to a Matrix homeserver room.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "homeserver", "env_attr": "homeserver_env", "label": "Homeserver URL", "placeholder": "https://matrix.org", "is_secret": False, "required": True},
            {"key": "access_token", "env_attr": "access_token_env", "label": "Access Token", "placeholder": "syt_...", "is_secret": True, "required": True},
            {"key": "room_id", "env_attr": "room_id_env", "label": "Room ID", "placeholder": "!abc:matrix.org", "is_secret": False, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Create or sign into a Matrix bot account in Element.",
            "Open Settings → Help & About → Access Token (or login API) and copy the token.",
            "Invite the bot to your target room, copy its internal Room ID (!...:matrix.org), and click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "google_chat",
        "name": "Google Chat",
        "icon": "💭",
        "category": "more",
        "description": "Connect Google Workspace Chat space webhook.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "webhook_url", "env_attr": "webhook_url_env", "label": "Google Chat Webhook URL", "placeholder": "https://chat.googleapis.com/...", "is_secret": True, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Open your Google Chat Space → Space Menu → Apps & integrations → Webhooks.",
            "Click + Add webhook, name it Hermclaw, copy the https://chat.googleapis.com/... URL, and click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "feishu",
        "name": "Feishu / Lark",
        "icon": "🪶",
        "category": "more",
        "description": "Connect Feishu / Lark custom bot webhook.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "webhook_url", "env_attr": "webhook_url_env", "label": "Feishu Webhook URL", "placeholder": "https://open.feishu.cn/...", "is_secret": True, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Open a Feishu/Lark group → Settings → Bots → Add Bot → Custom Bot.",
            "Copy the generated Webhook URL, paste it below, and click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "mattermost",
        "name": "Mattermost",
        "icon": "🧩",
        "category": "more",
        "description": "Connect Mattermost server URL & bot token.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "server_url", "env_attr": "server_url_env", "label": "Mattermost Server URL", "placeholder": "https://chat.example.com", "is_secret": False, "required": True},
            {"key": "token", "env_attr": "token_env", "label": "Personal / Bot Token", "placeholder": "...", "is_secret": True, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Open Mattermost System Console → Integrations → Bot Accounts (or Personal Access Tokens).",
            "Create a bot token, enter your server HTTPS URL and token below, and click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "twilio",
        "name": "Twilio SMS",
        "icon": "📱",
        "category": "more",
        "description": "Send & bridge SMS via Twilio Account SID, Auth Token & Number.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "account_sid", "env_attr": "account_sid_env", "label": "Account SID", "placeholder": "AC...", "is_secret": True, "required": True},
            {"key": "auth_token", "env_attr": "auth_token_env", "label": "Auth Token", "placeholder": "...", "is_secret": True, "required": True},
            {"key": "from_number", "env_attr": "from_number_env", "label": "From Number", "placeholder": "+15551234567", "is_secret": False, "required": True},
        ],
        "options": [],
        "setup_steps": [
            "Sign into console.twilio.com and copy your Account SID, Auth Token, and Twilio phone number (+E.164).",
            "Paste all three values below and click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
    {
        "id": "webhook",
        "name": "Custom Webhook",
        "icon": "🔗",
        "category": "more",
        "description": "Bridge generic inbound/outbound HTTP webhooks with optional HMAC secret.",
        "pkg_check": "httpx",
        "install_hint": "",
        "secrets": [
            {"key": "webhook_url", "env_attr": "webhook_url_env", "label": "Target Webhook URL", "placeholder": "https://...", "is_secret": True, "required": True},
            {"key": "secret", "env_attr": "secret_env", "label": "Signing Secret (optional)", "placeholder": "...", "is_secret": True, "required": False},
        ],
        "options": [],
        "setup_steps": [
            "Provide an HTTPS endpoint URL capable of receiving JSON POST payloads.",
            "Optionally set a shared Signing Secret for HMAC verification and click 🔌 Save & Connect.",
        ],
        "setup_note": "",
    },
]

SPEC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in CHANNEL_SPECS}


def _mask_preview(val: Optional[str], *, is_secret: bool) -> str:
    if not val:
        return ""
    if not is_secret:
        return val
    if len(val) <= 8:
        return "••••"
    return f"{val[:4]}…{val[-4:]}"


def _check_channel_deps(pkg_check: str) -> tuple[bool, str]:
    if not pkg_check:
        return True, "Ready"
    if pkg_check == "whatsapp_sidecar":
        node_ok = bool(shutil.which("node"))
        sidecar_dir = Path(__file__).resolve().parent.parent / "body" / "channels" / "whatsapp_sidecar"
        baileys_ok = (sidecar_dir / "node_modules" / "@whiskeysockets" / "baileys").exists()
        if not node_ok:
            return False, "Node.js (>=18) is not installed on PATH."
        if not baileys_ok:
            return False, "WhatsApp bridge packages not installed yet (`npm install` in whatsapp_sidecar)."
        return True, "Node.js + @whiskeysockets/baileys ready"
    try:
        importlib.import_module(pkg_check)
        return True, f"{pkg_check} installed"
    except Exception:
        return False, f"Python package '{pkg_check}' is not installed."


class ChannelBridgeManager:
    """Manages live messaging channel connections inside the Web Dashboard."""

    def __init__(self, svc: Any) -> None:
        self.svc = svc
        self._adapters: dict[str, Any] = {}
        self._errors: dict[str, str] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self._sessions: dict[tuple[str, str], str] = {}
        self._pending_pin_challenges: dict[tuple[str, str], str] = {}
        self._recent_inbound_media: dict[tuple[str, str], dict[str, Any]] = {}
        self._connecting: set[str] = set()
        self._auto_start_task: Optional[asyncio.Task[Any]] = None

    def _home(self) -> Path:
        return hermclaw_home()

    def _resolve_secret(self, var_name: str) -> Optional[str]:
        return _read_env_fallback(var_name, self._home())

    def get_channels_snapshot(self, channels_cfg: ChannelsConfig) -> list[dict[str, Any]]:
        """Build full non-secret status list for all supported messaging connectors."""
        out: list[dict[str, Any]] = []
        for spec in CHANNEL_SPECS:
            cid = spec["id"]
            cfg_obj = getattr(channels_cfg, cid, None)
            enabled = bool(getattr(cfg_obj, "enabled", False)) if cfg_obj is not None else False
            deps_ok, deps_detail = _check_channel_deps(spec.get("pkg_check", ""))

            fields_out: list[dict[str, Any]] = []
            creds_ready = True
            for f in spec.get("secrets", []):
                env_var = str(getattr(cfg_obj, f["env_attr"], "") or f["env_attr"].upper()) if cfg_obj else f["env_attr"]
                val = self._resolve_secret(env_var)
                present = bool(val)
                if f.get("required", True) and not present:
                    creds_ready = False
                fields_out.append({
                    "key": f["key"],
                    "label": f["label"],
                    "env_var": env_var,
                    "placeholder": f.get("placeholder", ""),
                    "is_secret": bool(f.get("is_secret", True)),
                    "required": bool(f.get("required", True)),
                    "configured": present,
                    "preview": _mask_preview(val, is_secret=bool(f.get("is_secret", True))),
                })

            opts_out: dict[str, Any] = {}
            for opt in spec.get("options", []):
                opts_out[opt["key"]] = getattr(cfg_obj, opt["key"], opt.get("default"))

            adapter = self._adapters.get(cid)
            qr_data = None
            if cid in self._connecting:
                live_status = "connecting"
                live_detail = "Connecting..."
            elif adapter is not None:
                h = adapter.health()
                qr_data = getattr(adapter, "_last_qr", None)
                if h.connected:
                    live_status = "connected"
                    live_detail = h.detail or "Connected"
                elif qr_data:
                    live_status = "awaiting_qr"
                    live_detail = "Scan QR code in WhatsApp → Linked Devices"
                else:
                    live_status = "connecting"
                    live_detail = h.detail or "Starting..."
            elif self._errors.get(cid):
                live_status = "error"
                live_detail = self._errors[cid]
            else:
                live_status = "stopped"
                live_detail = "Enabled in config (stopped)" if enabled else "Not connected"

            out.append({
                "id": cid,
                "name": spec["name"],
                "icon": spec["icon"],
                "category": spec["category"],
                "description": spec["description"],
                "enabled": enabled,
                "deps_ok": deps_ok,
                "deps_detail": deps_detail,
                "install_hint": spec.get("install_hint", ""),
                "creds_ready": creds_ready,
                "fields": fields_out,
                "options": spec.get("options", []),
                "option_values": opts_out,
                "live_status": live_status,
                "live_detail": live_detail,
                "qr_data": qr_data,
                "meta": dict(self._meta.get(cid, {})),
                "setup_steps": list(spec.get("setup_steps", [])),
                "setup_note": str(spec.get("setup_note", "")),
            })
        return out

    def _make_on_receive(self, channel_name: str) -> Callable[[Any], Any]:
        async def on_receive(msg: Any) -> None:
            adapter = self._adapters.get(channel_name)
            if adapter is None:
                return

            raw_text = str(getattr(msg, "text", "") or "").strip()
            msg_media = list(getattr(msg, "media_paths", None) or [])
            if not raw_text and not msg_media:
                return

            s_key = (channel_name, str(msg.external_user_id))
            cmd_token = raw_text.split()[0].lower().split("@")[0] if raw_text.startswith("/") else ""
            actor_id = f"{channel_name}:{msg.external_user_id}"

            try:
                rt = await self.svc.get_runtime()
                sentinel = getattr(rt, "sentinel", None) or getattr(
                    getattr(rt, "tool_dispatcher", None), "sentinel", None
                )

                # 0. Explicit /approve <approval_id> <pin> [once|task] or pending in-chat Security PIN reply
                if cmd_token == "/approve" and sentinel is not None:
                    parts = raw_text.split()
                    if len(parts) < 3:
                        await adapter.send(OutgoingMessage(text="Usage: /approve <approval_id> <PIN>", reply_to=msg.external_user_id))
                        return
                    ap_id = parts[1].strip()
                    pin_val = parts[2].strip()
                    scope_val = parts[3].strip().lower() if len(parts) > 3 else "once"
                    ok, vmsg = sentinel.verify_and_resolve_approval(
                        ap_id,
                        approved=True,
                        pin=pin_val,
                        decided_by=actor_id,
                        scope=scope_val if scope_val in ("once", "task") else "once",
                        allow_set_new_pin=False,
                    )
                    if ok:
                        if self._pending_pin_challenges.get(s_key) == ap_id:
                            self._pending_pin_challenges.pop(s_key, None)
                        if sentinel.store.has_security_pin():
                            sentinel.store.add_trusted_channel_owner(channel_name, str(msg.external_user_id))
                    await adapter.send(
                        OutgoingMessage(
                            text=(f"🔓 {vmsg}" if ok else f"⚠️ {vmsg}"),
                            reply_to=msg.external_user_id,
                        )
                    )
                    return

                pending_ap_id = self._pending_pin_challenges.get(s_key)
                if pending_ap_id and sentinel is not None and cmd_token not in ("/new", "/reset", "/help", "/status", "/unpair", "/pair"):
                    lowered = raw_text.lower()
                    if lowered in ("cancel", "/cancel", "deny", "/deny", "no", "abort", "stop"):
                        self._pending_pin_challenges.pop(s_key, None)
                        sentinel.verify_and_resolve_approval(
                            pending_ap_id, approved=False, decided_by=actor_id, scope="once"
                        )
                        await adapter.send(OutgoingMessage(text="✕ Action cancelled.", reply_to=msg.external_user_id))
                        return
                    pending_list = sentinel.store.list_approvals(status="pending", limit=25)
                    pending_obj = next((r for r in pending_list if r.approval_id == pending_ap_id), None)
                    if pending_obj is not None and not pending_obj.requires_pin:
                        if lowered in ("yes", "y", "ok", "approve", "allow", "once"):
                            scope_choice = "once"
                        elif lowered in ("task", "allow task", "always", "for this task"):
                            scope_choice = "task"
                        else:
                            await adapter.send(
                                OutgoingMessage(
                                    text="Reply 'yes' to allow once, 'task' to allow for this task, or 'cancel' to deny.",
                                    reply_to=msg.external_user_id,
                                )
                            )
                            return
                        ok, vmsg = sentinel.verify_and_resolve_approval(
                            pending_ap_id,
                            approved=True,
                            decided_by=actor_id,
                            scope=scope_choice,
                            allow_set_new_pin=False,
                        )
                        if ok or "already" in vmsg.lower() or "not found" in vmsg.lower():
                            self._pending_pin_challenges.pop(s_key, None)
                        await adapter.send(
                            OutgoingMessage(
                                text=("✓ Approved — continuing..." if ok else f"⏳ {vmsg}"),
                                reply_to=msg.external_user_id,
                            )
                        )
                        return

                    candidate_pin = raw_text[4:].strip() if cmd_token == "/pin" else raw_text
                    ok, vmsg = sentinel.verify_and_resolve_approval(
                        pending_ap_id,
                        approved=True,
                        pin=candidate_pin,
                        decided_by=actor_id,
                        scope="once",
                        allow_set_new_pin=False,
                    )
                    if ok:
                        self._pending_pin_challenges.pop(s_key, None)
                        if sentinel.store.has_security_pin():
                            sentinel.store.add_trusted_channel_owner(channel_name, str(msg.external_user_id))
                        await adapter.send(
                            OutgoingMessage(
                                text="🔓 Security PIN verified — proceeding now...",
                                reply_to=msg.external_user_id,
                            )
                        )
                        return
                    if "already" in vmsg.lower() or "not found" in vmsg.lower():
                        self._pending_pin_challenges.pop(s_key, None)
                        await adapter.send(
                            OutgoingMessage(
                                text="⏳ That Security PIN prompt expired or was already closed. Send your request again if needed.",
                                reply_to=msg.external_user_id,
                            )
                        )
                        return
                    await adapter.send(
                        OutgoingMessage(
                            text=f"⚠️ {vmsg}\nReply with your Security PIN to proceed, or reply 'cancel' to abort.",
                            reply_to=msg.external_user_id,
                        )
                    )
                    return

                if cmd_token in ("/new", "/reset"):
                    self._sessions.pop(s_key, None)
                    self._pending_pin_challenges.pop(s_key, None)
                    self._recent_inbound_media.pop(s_key, None)
                    await adapter.send(OutgoingMessage(text="🧹 Started a fresh Hermclaw session.", reply_to=msg.external_user_id))
                    self._errors.pop(channel_name, None)
                    return

                if cmd_token == "/pair" and sentinel is not None:
                    parts = raw_text.split(maxsplit=1)
                    if sentinel.store._is_group_chat_id(str(msg.external_user_id)):
                        await adapter.send(
                            OutgoingMessage(
                                text="⚠️ Owner pairing is only allowed in a private 1-on-1 DM chat.",
                                reply_to=msg.external_user_id,
                            )
                        )
                        return
                    if not sentinel.store.has_security_pin():
                        await adapter.send(
                            OutgoingMessage(
                                text="ℹ️ Set a 4–8 digit Security PIN in Dashboard → SENTINEL first, then send /pair <PIN>.",
                                reply_to=msg.external_user_id,
                            )
                        )
                        return
                    if len(parts) < 2 or not parts[1].strip():
                        await adapter.send(OutgoingMessage(text="Usage: /pair <Security PIN>", reply_to=msg.external_user_id))
                        return
                    locked, wait_s = sentinel._pin_tracker.check_locked(actor_id)
                    if locked:
                        await adapter.send(
                            OutgoingMessage(
                                text=f"⚠️ Too many wrong Security PIN attempts. Wait {wait_s}s and try again.",
                                reply_to=msg.external_user_id,
                            )
                        )
                        return
                    if sentinel.store.verify_security_pin(parts[1].strip()):
                        sentinel._pin_tracker.reset(actor_id)
                        sentinel.store.add_trusted_channel_owner(channel_name, str(msg.external_user_id))
                        await adapter.send(
                            OutgoingMessage(
                                text=(
                                    "🔓 Verified! This chat is now trusted as your Hermclaw owner chat.\n"
                                    "Normal tasks will run smoothly without routine PIN prompts; critical OS/destructive actions will still ask for your PIN."
                                ),
                                reply_to=msg.external_user_id,
                            )
                        )
                    else:
                        rem, wait_s = sentinel._pin_tracker.record_failure(actor_id)
                        msg_err = (
                            f"Too many wrong Security PIN attempts. Wait {wait_s}s."
                            if rem == 0
                            else f"Incorrect Security PIN ({rem} attempt(s) left)."
                        )
                        await adapter.send(OutgoingMessage(text=f"⚠️ {msg_err}", reply_to=msg.external_user_id))
                    return

                if cmd_token == "/unpair" and sentinel is not None:
                    sentinel.store.remove_trusted_channel_owner(channel_name, str(msg.external_user_id))
                    await adapter.send(
                        OutgoingMessage(text="🔒 Removed trusted owner pairing for this chat.", reply_to=msg.external_user_id)
                    )
                    return

                if cmd_token == "/help":
                    help_text = (
                        "🤖 Hermclaw Commands\n"
                        "/new or /reset — Start a fresh conversation\n"
                        "/status — Show active AI model, PIN & pairing status\n"
                        "/pair <PIN> — Trust this private chat as owner (skip routine PIN prompts)\n"
                        "/unpair — Revoke trusted owner pairing for this chat\n"
                        "/approve <id> <PIN> — Confirm a PIN-protected action\n"
                        "/help — Show this message\n\n"
                        "Send any message to chat with Hermclaw."
                    )
                    await adapter.send(OutgoingMessage(text=help_text, reply_to=msg.external_user_id))
                    self._errors.pop(channel_name, None)
                    return

                if cmd_token == "/status":
                    active_model = getattr(getattr(rt.agent, "model_config", None), "model_name", "unknown")
                    active_provider = getattr(getattr(rt.agent, "model_config", None), "provider", "unknown")
                    sid = self._sessions.get(s_key) or "(new session)"
                    pin_state = "Configured ✓" if (sentinel and sentinel.store.has_security_pin()) else "Not set (use Dashboard → SENTINEL)"
                    paired_state = (
                        "Verified ✓ (smart PIN mode)"
                        if (sentinel and sentinel.store.is_trusted_channel_owner(channel_name, str(msg.external_user_id)))
                        else "Unpaired (send /pair <PIN>)"
                    )
                    status_text = (
                        f"ℹ️ Hermclaw Status\n"
                        f"Channel: {channel_name}\n"
                        f"Model: {active_model} ({active_provider})\n"
                        f"Security PIN: {pin_state}\n"
                        f"Owner Chat: {paired_state}\n"
                        f"Session: {sid}"
                    )
                    await adapter.send(OutgoingMessage(text=status_text, reply_to=msg.external_user_id))
                    self._errors.pop(channel_name, None)
                    return

                from hermclaw.tools.media_utils import async_prepare_inbound_channel_prompt

                prompt_text, direct_ack = await async_prepare_inbound_channel_prompt(
                    channel_name,
                    raw_text,
                    msg_media,
                    s_key,
                    self._recent_inbound_media,
                )
                if direct_ack is not None:
                    await adapter.send(OutgoingMessage(text=direct_ack, reply_to=msg.external_user_id))
                    self._errors.pop(channel_name, None)
                    return
                if not prompt_text:
                    return

                session_id = self._sessions.get(s_key)
                if session_id is None or await rt.memory_store.a_get_session(session_id) is None:
                    session_id = await rt.memory_store.a_create_session(
                        channel=channel_name,
                        model=rt.agent.model_config.model_name,
                    )
                    self._sessions[s_key] = session_id

                from hermclaw.sentinel.models import ExecutionContext, TrustLevel

                task_id = f"ch_{channel_name}_{uuid.uuid4().hex[:8]}"
                is_paired_owner = bool(
                    sentinel is not None
                    and sentinel.store.has_security_pin()
                    and sentinel.store.is_trusted_channel_owner(channel_name, str(msg.external_user_id))
                )
                ctx = ExecutionContext(
                    principal_id=actor_id,
                    agent_id="primary",
                    profile=self.svc.profile,
                    session_id=session_id,
                    task_id=task_id,
                    channel=channel_name,
                    source_trust=(
                        TrustLevel.USER_AUTHORIZED
                        if is_paired_owner
                        else TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
                    ),
                    interactive_approver=False,
                    surface=channel_name,
                )

                notified_ap_ids: set[str] = set()

                async def _notify_channel_approval(req: Any) -> None:
                    notified_ap_ids.add(req.approval_id)
                    self._pending_pin_challenges[s_key] = req.approval_id
                    pin_set = bool(sentinel and sentinel.store.has_security_pin())
                    cmd_preview = ""
                    if isinstance(getattr(req, "args_summary", None), dict):
                        cmd_preview = str(
                            req.args_summary.get("command")
                            or req.args_summary.get("path")
                            or getattr(req, "target_resource", "")
                            or ""
                        )[:140]
                    proc_label = f"{req.tool_name}" + (f" ({cmd_preview})" if cmd_preview else "")
                    if getattr(req, "requires_pin", False):
                        if pin_set:
                            prompt_txt = (
                                f"🔐 Security PIN Required [{req.approval_id}]\n"
                                f"Process: {proc_label}\n"
                                f"Reason: {req.reason}\n\n"
                                "Reply with your Security PIN to proceed, or reply 'cancel' to deny."
                            )
                        else:
                            prompt_txt = (
                                f"🔐 Security PIN Required [{req.approval_id}]\n"
                                f"Process: {proc_label}\n"
                                f"Reason: {req.reason}\n\n"
                                "No custom Security PIN is configured yet.\n"
                                "• Set a 4–8 digit PIN in Dashboard → SENTINEL → Security PIN Lock so next time you can type it straight here, OR\n"
                                "• Approve inside Dashboard SENTINEL HUD using the one-time confirmation code shown there (or reply with that code here)."
                            )
                    else:
                        prompt_txt = (
                            f"⚠️ Confirmation Needed [{req.approval_id}]\n"
                            f"Process: {proc_label}\n"
                            f"Reason: {req.reason}\n\n"
                            "Reply 'yes' to allow once, 'task' to allow for this task, or 'cancel' to deny."
                        )
                    await adapter.send(OutgoingMessage(text=prompt_txt, reply_to=msg.external_user_id))

                if sentinel is not None and hasattr(sentinel, "register_task_approval_notifier"):
                    sentinel.register_task_approval_notifier(task_id, _notify_channel_approval)

                from hermclaw.body.channels.progress import run_turn_with_channel_progress

                try:
                    result = await run_turn_with_channel_progress(
                        rt.agent,
                        adapter,
                        session_id=session_id,
                        prompt_text=prompt_text,
                        reply_to=msg.external_user_id,
                        execution_context=ctx,
                    )
                finally:
                    if sentinel is not None and hasattr(sentinel, "unregister_task_approval_notifier"):
                        sentinel.unregister_task_approval_notifier(task_id)
                    if self._pending_pin_challenges.get(s_key) in notified_ap_ids:
                        self._pending_pin_challenges.pop(s_key, None)

                reply_text = str(getattr(result, "text", "") or "").strip()
                reply_media = [
                    str(p) for p in (getattr(result, "media_paths", None) or []) if str(p).strip()
                ]
                if reply_text or reply_media:
                    await adapter.send(
                        OutgoingMessage(
                            text=reply_text or "📸 Screenshot captured.",
                            reply_to=msg.external_user_id,
                            media_paths=reply_media,
                        )
                    )
                    hub = getattr(self.svc, "_sentinel_hub", None)
                    if hub is not None and callable(getattr(hub, "broadcast", None)):
                        try:
                            await hub.broadcast({
                                "type": "chat_session_updated",
                                "session_id": session_id,
                                "channel": channel_name,
                            })
                        except Exception:
                            pass
                else:
                    stop_reason = str(getattr(result, "stop_reason", "") or "").strip() or "no_text"
                    await adapter.send(
                        OutgoingMessage(
                            text=f"⚠️ Hermclaw finished the turn ({stop_reason}) without text output. Try again or run /status.",
                            reply_to=msg.external_user_id,
                        )
                    )
                self._errors.pop(channel_name, None)
            except Exception as exc:
                from hermclaw.sentinel.store import sanitize_for_log

                rt_obj = getattr(self.svc, "_runtime", None)
                mcfg = getattr(getattr(rt_obj, "agent", None), "model_config", None)
                model_label = getattr(mcfg, "model_name", None) or getattr(self.svc, "_current_model", None) or "configured model"
                err_summary = (str(sanitize_for_log(str(exc))).strip() or type(exc).__name__)[:240]
                self._errors[channel_name] = err_summary
                logger.warning("dashboard.channel_message_failed", channel=channel_name, error=err_summary)
                try:
                    notice = (
                        f"⚠️ Hermclaw received your message, but the active AI model ({model_label}) failed: "
                        f"{err_summary}\n\n"
                        "Switch to a working model in Dashboard → Saved Models / AI Engine Config."
                    )
                    await adapter.send(OutgoingMessage(text=notice, reply_to=msg.external_user_id))
                except Exception as send_exc:
                    logger.warning("dashboard.channel_error_reply_failed", channel=channel_name, error=str(send_exc))

        return on_receive

    async def verify_telegram_token(self, token: str) -> dict[str, Any]:
        try:
            from hermclaw.body.channels.telegram_network import build_telegram_httpx_async_client

            async with await build_telegram_httpx_async_client(timeout=25.0) as client:
                resp = await client.get(f"https://api.telegram.org/bot{token}/getMe")
                data = resp.json()
            if data.get("ok"):
                u = (data.get("result") or {}).get("username") or ""
                return {"ok": True, "bot_username": u}
            return {"ok": False, "error": str(data.get("description") or "Telegram rejected token")}
        except Exception as exc:
            return {"ok": False, "error": f"Could not reach Telegram ({type(exc).__name__})"}

    async def connect_channel(self, channel_id: str, cfg: HermclawConfig) -> dict[str, Any]:
        """Instantiate and start one messaging channel adapter safely inside the Dashboard."""
        cid = str(channel_id or "").strip().lower()
        if cid not in SPEC_BY_ID:
            raise ValueError(f"Unknown channel '{cid}'.")

        await self.disconnect_channel(cid)
        self._errors.pop(cid, None)

        spec = SPEC_BY_ID[cid]
        deps_ok, deps_detail = _check_channel_deps(spec.get("pkg_check", ""))
        if not deps_ok:
            self._errors[cid] = deps_detail
            return {"ok": False, "error": deps_detail}

        # Check SENTINEL 2-Way Telegram polling conflict when both use the same bot token
        if cid == "telegram":
            rt = getattr(self.svc, "_runtime", None)
            sen = getattr(rt, "sentinel", None) if rt is not None else getattr(self.svc, "_sentinel_fallback", None)
            an = getattr(sen, "alert_notifier", None) if sen is not None else None
            if an is not None:
                st = an.get_status()
                same_tok = (
                    self._resolve_secret(cfg.body.channels.telegram.bot_token_env)
                    == (an._resolve_targets().get("telegram_bot_token") if hasattr(an, "_resolve_targets") else None)
                )
                if st.get("polling_active") and same_tok:
                    msg = (
                        "SENTINEL 2-Way Phone Control is currently polling the same Telegram bot token. "
                        "Turn off 2-Way Phone Control in SENTINEL (1-way alerts stay active!) before starting Telegram Chat."
                    )
                    self._errors[cid] = msg
                    return {"ok": False, "error": msg}

        # Build isolated shallow copy of ChannelsConfig with ONLY target channel enabled
        channels_dump = cfg.body.channels.model_dump()
        for k in list(channels_dump.keys()):
            if isinstance(channels_dump[k], dict) and "enabled" in channels_dump[k]:
                channels_dump[k]["enabled"] = (k == cid)
        single_cfg = ChannelsConfig.model_validate(channels_dump)

        adapters = build_enabled_channels(single_cfg, self._resolve_secret)
        adapter = adapters.get(cid)
        if adapter is None:
            missing = [f["label"] for f in spec.get("secrets", []) if f.get("required", True)]
            msg = f"Missing required credentials for {spec['name']}: {', '.join(missing) or 'not configured'}"
            self._errors[cid] = msg
            return {"ok": False, "error": msg}

        self._connecting.add(cid)
        try:
            if cid == "whatsapp":
                wa_auth_dir = (self._home() / "whatsapp_auth").resolve()
                wa_auth_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.environ.setdefault("HERMCLAW_WHATSAPP_AUTH_DIR", str(wa_auth_dir))
            if cid == "telegram":
                tok = self._resolve_secret(cfg.body.channels.telegram.bot_token_env)
                if tok:
                    meta = await self.verify_telegram_token(tok)
                    if not meta.get("ok"):
                        self._errors[cid] = str(meta.get("error") or "Telegram verification failed")
                        return {"ok": False, "error": self._errors[cid]}
                    self._meta[cid] = {"bot_username": meta.get("bot_username", "")}

            adapter.on_receive = self._make_on_receive(cid)
            await adapter.start()
            self._adapters[cid] = adapter
            # Give WhatsApp sidecar a tiny beat to emit an initial QR frame if unlinked
            if cid == "whatsapp":
                await asyncio.sleep(0.5)
            h = adapter.health()
            return {
                "ok": True,
                "channel_id": cid,
                "connected": h.connected,
                "detail": h.detail,
                "qr_data": getattr(adapter, "_last_qr", None),
                "meta": dict(self._meta.get(cid, {})),
            }
        except Exception as exc:
            err_msg = f"Failed to start {spec['name']}: {type(exc).__name__}: {exc}"
            self._errors[cid] = err_msg
            try:
                await adapter.stop()
            except Exception:
                pass
            return {"ok": False, "error": err_msg}
        finally:
            self._connecting.discard(cid)

    async def disconnect_channel(self, channel_id: str) -> None:
        cid = str(channel_id or "").strip().lower()
        adapter = self._adapters.pop(cid, None)
        self._errors.pop(cid, None)
        if adapter is not None:
            try:
                await adapter.stop()
            except Exception as exc:
                logger.debug("dashboard.channel_stop_error", channel=cid, error=str(exc))

    async def start_enabled_in_background(self, cfg: HermclawConfig) -> None:
        """Auto-connect enabled external channels asynchronously during Dashboard server startup."""
        async def _runner() -> None:
            for spec in CHANNEL_SPECS:
                cid = spec["id"]
                ch_cfg = getattr(cfg.body.channels, cid, None)
                if ch_cfg is not None and bool(getattr(ch_cfg, "enabled", False)):
                    # Only auto-connect if required credentials exist & deps installed
                    deps_ok, _ = _check_channel_deps(spec.get("pkg_check", ""))
                    if not deps_ok:
                        continue
                    has_reqs = all(
                        bool(self._resolve_secret(getattr(ch_cfg, f["env_attr"], "")))
                        for f in spec.get("secrets", [])
                        if f.get("required", True)
                    )
                    if has_reqs:
                        delays = (5.0, 12.0, 25.0)
                        res = await self.connect_channel(cid, cfg)
                        for delay in delays:
                            if res.get("ok"):
                                break
                            err_low = str(res.get("error") or "").lower()
                            if not any(k in err_low for k in ("reach", "timeout", "connect", "network", "dns", "temporar")):
                                break
                            logger.info("dashboard.channel_autostart_retry", channel=cid, delay_s=delay)
                            await asyncio.sleep(delay)
                            res = await self.connect_channel(cid, cfg)

        self._auto_start_task = asyncio.create_task(_runner(), name="dashboard-channels-autostart")

    async def stop_all(self) -> None:
        if self._auto_start_task is not None and not self._auto_start_task.done():
            self._auto_start_task.cancel()
            try:
                await self._auto_start_task
            except (asyncio.CancelledError, Exception):
                pass
            self._auto_start_task = None
        for cid in list(self._adapters.keys()):
            await self.disconnect_channel(cid)
