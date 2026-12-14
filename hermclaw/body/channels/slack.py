"""Slack channel, via slack_bolt's AsyncApp over Socket Mode (no public
webhook URL needed, matching the local-first design). Constructor-
injectable app/handler for testing, same pattern as the other adapters.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any, Optional

import httpx
import structlog

from hermclaw.body.channels.base import ChannelAdapter, ChannelHealth, IncomingMessage, OutgoingMessage
from hermclaw.config import hermclaw_home

logger = structlog.get_logger(__name__)


class SlackChannel(ChannelAdapter):
    def __init__(
        self,
        bot_token: str,
        app_token: str,
        app: Optional[Any] = None,
        handler: Optional[Any] = None,
    ) -> None:
        super().__init__()
        self.bot_token = bot_token
        self.app_token = app_token
        self._app = app
        self._handler = handler
        self._connected = False

    def _build_app(self) -> Any:
        from slack_bolt.async_app import AsyncApp

        return AsyncApp(token=self.bot_token)

    async def _download_inbound_files(self, event: dict[str, Any], channel: str) -> list[str]:
        from hermclaw.tools.media_utils import ALLOWED_INBOUND_EXTENSIONS, build_inbox_attachment_path

        files = event.get("files") or []
        if not isinstance(files, (list, tuple)) or not files:
            return []
        saved: list[str] = []
        headers = {"Authorization": f"Bearer {self.bot_token}"} if self.bot_token else {}
        for fobj in list(files)[:5]:
            if not isinstance(fobj, dict):
                continue
            size = int(fobj.get("size") or 0)
            if size > 25 * 1024 * 1024:
                continue
            fname = str(fobj.get("name") or "")
            ext = Path(fname).suffix.lower()
            if not ext and fobj.get("filetype"):
                ext = f".{str(fobj['filetype']).lower().lstrip('.')}"
            if ext not in ALLOWED_INBOUND_EXTENSIONS:
                continue
            dest = build_inbox_attachment_path("slack", channel, ext, home_dir=hermclaw_home())
            try:
                inline_bytes = fobj.get("_content_bytes")
                if isinstance(inline_bytes, (bytes, bytearray)):
                    dest.write_bytes(bytes(inline_bytes))
                else:
                    url = str(fobj.get("url_private_download") or fobj.get("url_private") or "").strip()
                    if not url.startswith("https://"):
                        continue
                    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                        resp = await client.get(url, headers=headers)
                        resp.raise_for_status()
                        dest.write_bytes(resp.content)
                if dest.is_file():
                    saved.append(str(dest.resolve()))
            except Exception as exc:
                logger.warning("slack.inbound_file_failed", error=str(exc))
        return saved

    def _register_handlers(self, app: Any) -> None:
        @app.event("message")
        async def handle_message(event: dict[str, Any], say: Any) -> None:
            channel = event.get("channel")
            if not channel or event.get("bot_id"):
                return
            text = str(event.get("text") or "")
            media_paths = await self._download_inbound_files(event, str(channel))
            if not text.strip() and not media_paths:
                return
            await self._emit(
                IncomingMessage(
                    channel="slack",
                    external_user_id=str(channel),
                    text=text,
                    raw=event,
                    media_paths=media_paths,
                )
            )

    async def start(self) -> None:
        from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

        if self._app is None:
            self._app = self._build_app()
        # Registered here (not inside _build_app) so an injected test app
        # gets wired up identically to one Hermclaw builds itself.
        self._register_handlers(self._app)
        if self._handler is None:
            self._handler = AsyncSocketModeHandler(self._app, self.app_token)
        await self._handler.connect_async()
        self._connected = True
        logger.info("slack.started", mode="socket_mode")

    async def stop(self) -> None:
        if self._handler is not None:
            await self._handler.disconnect_async()
        self._connected = False

    async def send_progress_handle(self, reply_to: str, initial_text: str) -> Optional[str]:
        if self._app is None:
            return None
        post_fn = getattr(getattr(self._app, "client", None), "chat_postMessage", None)
        if not callable(post_fn):
            return None
        with contextlib.suppress(Exception):
            resp = await post_fn(channel=reply_to, text=initial_text[:3000])
            ts = resp.get("ts") if isinstance(resp, dict) else getattr(resp, "get", lambda _k: None)("ts")
            if ts:
                return str(ts)
        return None

    async def update_progress_handle(self, reply_to: str, handle: str, text: str) -> bool:
        if self._app is None:
            return False
        upd_fn = getattr(getattr(self._app, "client", None), "chat_update", None)
        if not callable(upd_fn):
            return False
        try:
            await upd_fn(channel=reply_to, ts=handle, text=text[:3000])
            return True
        except Exception:
            return False

    async def delete_progress_handle(self, reply_to: str, handle: str) -> None:
        if self._app is None:
            return
        del_fn = getattr(getattr(self._app, "client", None), "chat_delete", None)
        if callable(del_fn):
            with contextlib.suppress(Exception):
                await del_fn(channel=reply_to, ts=handle)

    async def send(self, message: OutgoingMessage) -> None:
        if self._app is None:
            raise RuntimeError("SlackChannel.send() called before start()")
        if (message.text or "").strip():
            await self._app.client.chat_postMessage(channel=message.reply_to, text=message.text)
        raw_media = getattr(message, "media_paths", None) or []
        upload_fn = getattr(self._app.client, "files_upload_v2", None)
        if raw_media and callable(upload_fn):
            from hermclaw.tools.media_utils import resolve_safe_media_file

            for rp in raw_media:
                resolved = resolve_safe_media_file(rp, allow_svg=True)
                if resolved is not None:
                    await upload_fn(channel=message.reply_to, file=str(resolved), title=resolved.name)

    def health(self) -> ChannelHealth:
        return ChannelHealth(connected=self._connected, detail="socket_mode")
