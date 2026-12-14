"""Discord channel, via discord.py's async Client. Constructor-injectable
client for testing, same pattern as the Telegram adapter."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.body.channels.base import ChannelAdapter, ChannelHealth, IncomingMessage, OutgoingMessage
from hermclaw.config import hermclaw_home

logger = structlog.get_logger(__name__)


class DiscordChannel(ChannelAdapter):
    def __init__(self, bot_token: str, client: Optional[Any] = None) -> None:
        super().__init__()
        self.bot_token = bot_token
        self._client = client
        self._task: Optional[asyncio.Task] = None
        self._connected = False
        self._progress_msgs: dict[str, Any] = {}

    def _build_client(self) -> Any:
        import discord

        intents = discord.Intents.default()
        intents.message_content = True
        return discord.Client(intents=intents)

    async def _download_inbound_attachments(self, message: Any, channel_id: str) -> list[str]:
        from hermclaw.tools.media_utils import ALLOWED_INBOUND_EXTENSIONS, build_inbox_attachment_path

        attachments = getattr(message, "attachments", None) or []
        saved: list[str] = []
        mime_ext = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
            "audio/ogg": ".ogg",
            "audio/mpeg": ".mp3",
            "application/pdf": ".pdf",
            "text/plain": ".txt",
        }
        for att in list(attachments)[:5]:
            size = int(getattr(att, "size", 0) or 0)
            if size > 25 * 1024 * 1024:
                continue
            fname = str(getattr(att, "filename", "") or "")
            ctype = str(getattr(att, "content_type", "") or "").lower().split(";", 1)[0]
            ext = Path(fname).suffix.lower()
            if ext not in ALLOWED_INBOUND_EXTENSIONS:
                ext = mime_ext.get(ctype, "")
            if ext not in ALLOWED_INBOUND_EXTENSIONS:
                continue
            dest = build_inbox_attachment_path("discord", channel_id, ext, home_dir=hermclaw_home())
            try:
                save_fn = getattr(att, "save", None)
                read_fn = getattr(att, "read", None)
                if callable(save_fn):
                    await save_fn(dest)
                elif callable(read_fn):
                    dest.write_bytes(bytes(await read_fn()))
                if dest.is_file():
                    saved.append(str(dest.resolve()))
            except Exception as exc:
                logger.warning("discord.inbound_media_failed", error=str(exc))
        return saved

    def _register_handlers(self, client: Any) -> None:
        @client.event
        async def on_message(message: Any) -> None:
            if client.user is not None and message.author.id == client.user.id:
                return
            channel_id = str(message.channel.id)
            text = str(getattr(message, "content", "") or "")
            media_paths = await self._download_inbound_attachments(message, channel_id)
            if not text.strip() and not media_paths:
                return
            await self._emit(
                IncomingMessage(
                    channel="discord",
                    external_user_id=channel_id,
                    text=text,
                    raw=message,
                    media_paths=media_paths,
                )
            )

    async def start(self) -> None:
        if self._client is None:
            self._client = self._build_client()
        # Registered here (not inside _build_client) so an injected test
        # client gets wired up identically to one Hermclaw builds itself.
        self._register_handlers(self._client)
        self._task = asyncio.create_task(self._client.start(self.bot_token))
        self._connected = True
        logger.info("discord.started")

    async def stop(self) -> None:
        self._progress_msgs.clear()
        if self._client is not None:
            await self._client.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        self._connected = False

    async def _resolve_channel(self, channel_id_str: str) -> Any:
        if self._client is None:
            raise RuntimeError("DiscordChannel called before start()")
        channel = self._client.get_channel(int(channel_id_str))
        if channel is None:
            channel = await self._client.fetch_channel(int(channel_id_str))
        return channel

    async def send_typing(self, channel_id: Any) -> None:
        if self._client is None:
            return
        with contextlib.suppress(Exception):
            channel = await self._resolve_channel(str(channel_id))
            trig = getattr(channel, "trigger_typing", None)
            if callable(trig):
                await trig()

    async def send_progress_handle(self, reply_to: str, initial_text: str) -> Optional[str]:
        if self._client is None:
            return None
        with contextlib.suppress(Exception):
            channel = await self._resolve_channel(str(reply_to))
            sent = await channel.send(initial_text[:1950])
            msg_id = str(getattr(sent, "id", "") or id(sent))
            key = f"{reply_to}:{msg_id}"
            self._progress_msgs[key] = sent
            return key
        return None

    async def update_progress_handle(self, reply_to: str, handle: str, text: str) -> bool:
        msg_obj = self._progress_msgs.get(handle)
        if msg_obj is None:
            return False
        edit_fn = getattr(msg_obj, "edit", None)
        if not callable(edit_fn):
            return False
        try:
            await edit_fn(content=text[:1950])
            return True
        except Exception:
            return False

    async def delete_progress_handle(self, reply_to: str, handle: str) -> None:
        msg_obj = self._progress_msgs.pop(handle, None)
        if msg_obj is None:
            return
        del_fn = getattr(msg_obj, "delete", None)
        if callable(del_fn):
            with contextlib.suppress(Exception):
                await del_fn()

    async def send(self, message: OutgoingMessage) -> None:
        if self._client is None:
            raise RuntimeError("DiscordChannel.send() called before start()")
        channel = await self._resolve_channel(message.reply_to)
        raw_media = getattr(message, "media_paths", None) or []
        if raw_media:
            from hermclaw.tools.media_utils import resolve_safe_media_file

            valid_paths = [p for rp in raw_media if (p := resolve_safe_media_file(rp, allow_svg=True)) is not None]
            if valid_paths:
                try:
                    import discord

                    files = [discord.File(str(p)) for p in valid_paths]
                    await channel.send(message.text or None, files=files)
                    return
                except Exception:
                    pass
        await channel.send(message.text)

    def health(self) -> ChannelHealth:
        return ChannelHealth(connected=self._connected)
