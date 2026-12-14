"""Telegram channel, via python-telegram-bot's async Application.

Connection architecture adapted from hermes-agent (`TelegramAdapter`):
- Separate ``HTTPXRequest`` pools for general Bot API requests and long-poll ``getUpdates``
- CLOSE_WAIT-safe ``httpx.Limits`` keepalive bounds
- ``TelegramFallbackTransport`` (DoH IP discovery + sticky IPv4 failover preserving TLS SNI) or explicit proxy
- Resilient ``initialize()`` retry ladder + best-effort ``delete_webhook()`` before polling
- Bounded ``start_polling()`` / ``stop()`` + automatic reconnect on network drops / 409 conflict reporting
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx
import structlog

from hermclaw.body.channels.base import ChannelAdapter, ChannelHealth, IncomingMessage, OutgoingMessage
from hermclaw.body.channels.telegram_network import (
    TelegramFallbackTransport,
    chunk_telegram_message,
    discover_fallback_ips,
    normalize_telegram_chat_id,
    parse_fallback_ip_env,
    platform_httpx_limits,
    resolve_telegram_proxy_url,
)
from hermclaw.config import hermclaw_home

logger = structlog.get_logger(__name__)

_UPDATER_STOP_TIMEOUT = 15.0
_UPDATER_START_TIMEOUT = 30.0
_INIT_TIMEOUT = 25.0
_HEARTBEAT_INTERVAL_S = 90.0


def _looks_like_conflict(err: Exception) -> bool:
    name = type(err).__name__.lower()
    txt = str(err).lower()
    return "conflict" in name or "conflict" in txt or "terminated by other getupdates" in txt


def _looks_like_network_error(err: Exception) -> bool:
    name = type(err).__name__.lower()
    if any(k in name for k in ("network", "timedout", "timeout", "connect", "pool")):
        return True
    return isinstance(err, (TimeoutError, asyncio.TimeoutError, OSError, httpx.HTTPError))


class TelegramChannel(ChannelAdapter):
    def __init__(self, bot_token: str, mode: str = "polling", application: Optional[Any] = None) -> None:
        super().__init__()
        self.bot_token = bot_token
        self.mode = mode
        self._application = application
        self._connected = False
        self._last_error: Optional[str] = None
        self._fallback_transports: list[TelegramFallbackTransport] = []
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._reconnect_task: Optional[asyncio.Task[Any]] = None
        self._heartbeat_task: Optional[asyncio.Task[Any]] = None
        self._network_error_count = 0
        self._stopping = False

    async def _build_application_async(self) -> Any:
        from telegram.ext import Application
        from telegram.request import HTTPXRequest

        pool_size = int(os.environ.get("HERMCLAW_TELEGRAM_HTTP_POOL_SIZE", "256") or "256")
        request_kwargs: dict[str, Any] = {
            "connection_pool_size": pool_size,
            "pool_timeout": 8.0,
            "connect_timeout": 15.0,
            "read_timeout": 25.0,
            "write_timeout": 25.0,
        }
        base_limits = platform_httpx_limits(max_connections=pool_size)
        disable_fallback = os.environ.get("HERMCLAW_TELEGRAM_DISABLE_FALLBACK_IPS", "").strip().lower() in {
            "1", "true", "yes", "on"
        }

        fallback_ips = parse_fallback_ip_env(os.environ.get("HERMCLAW_TELEGRAM_FALLBACK_IPS"))
        if not fallback_ips and not disable_fallback:
            fallback_ips = await discover_fallback_ips()

        proxy_url = resolve_telegram_proxy_url(["api.telegram.org", *fallback_ips])
        if proxy_url:
            logger.info("telegram.proxy_active", proxy=proxy_url)
            req = HTTPXRequest(**request_kwargs, proxy=proxy_url, httpx_kwargs={"limits": base_limits})
            upd_req = HTTPXRequest(**request_kwargs, proxy=proxy_url, httpx_kwargs={"limits": base_limits})
        elif fallback_ips and not disable_fallback:
            logger.info("telegram.fallback_ips_ready", ips=fallback_ips)
            t1 = TelegramFallbackTransport(fallback_ips, limits=base_limits)
            t2 = TelegramFallbackTransport(fallback_ips, limits=base_limits)
            self._fallback_transports.extend([t1, t2])
            req = HTTPXRequest(**request_kwargs, httpx_kwargs={"transport": t1})
            upd_req = HTTPXRequest(**request_kwargs, httpx_kwargs={"transport": t2})
        else:
            req = HTTPXRequest(**request_kwargs, httpx_kwargs={"limits": base_limits})
            upd_req = HTTPXRequest(**request_kwargs, httpx_kwargs={"limits": base_limits})

        return (
            Application.builder()
            .token(self.bot_token)
            .request(req)
            .get_updates_request(upd_req)
            .concurrent_updates(True)
            .build()
        )

    def _build_application(self) -> Any:
        from telegram.ext import Application

        return (
            Application.builder()
            .token(self.bot_token)
            .connect_timeout(15.0)
            .read_timeout(25.0)
            .write_timeout(25.0)
            .pool_timeout(8.0)
            .get_updates_connect_timeout(15.0)
            .get_updates_read_timeout(30.0)
            .build()
        )

    @staticmethod
    def _pick_telegram_attachment(message: Any) -> tuple[Any, str]:
        """Select the highest-priority downloadable attachment and file extension from a Telegram message."""
        from hermclaw.tools.media_utils import ALLOWED_INBOUND_EXTENSIONS, IMAGE_EXTENSIONS

        mime_to_ext = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
            "image/gif": ".gif",
            "image/bmp": ".bmp",
            "audio/ogg": ".ogg",
            "audio/opus": ".ogg",
            "audio/mpeg": ".mp3",
            "audio/mp3": ".mp3",
            "audio/mp4": ".m4a",
            "audio/x-m4a": ".m4a",
            "audio/wav": ".wav",
            "audio/x-wav": ".wav",
            "audio/flac": ".flac",
            "audio/aac": ".aac",
            "audio/webm": ".webm",
            "application/pdf": ".pdf",
            "text/plain": ".txt",
            "text/markdown": ".md",
            "text/csv": ".csv",
            "application/json": ".json",
        }

        photos = getattr(message, "photo", None)
        if isinstance(photos, (list, tuple)) and len(photos) > 0:
            return photos[-1], ".jpg"

        voice = getattr(message, "voice", None)
        if voice is not None:
            mime = str(getattr(voice, "mime_type", "") or "").lower()
            return voice, mime_to_ext.get(mime, ".ogg")

        audio = getattr(message, "audio", None)
        if audio is not None:
            mime = str(getattr(audio, "mime_type", "") or "").lower()
            name = str(getattr(audio, "file_name", "") or "")
            ext = Path(name).suffix.lower()
            if ext in ALLOWED_INBOUND_EXTENSIONS:
                return audio, ext
            return audio, mime_to_ext.get(mime, ".mp3")

        doc = getattr(message, "document", None)
        if doc is not None:
            mime = str(getattr(doc, "mime_type", "") or "").lower()
            doc_name = str(getattr(doc, "file_name", "") or "")
            doc_ext = Path(doc_name).suffix.lower()
            if doc_ext in ALLOWED_INBOUND_EXTENSIONS:
                return doc, doc_ext
            if mime in mime_to_ext:
                return doc, mime_to_ext[mime]
            if mime.startswith("image/"):
                guessed = f".{mime.split('/', 1)[1].split(';', 1)[0]}"
                return doc, guessed if guessed in IMAGE_EXTENSIONS else ".jpg"
            if mime.startswith("audio/"):
                return doc, ".mp3"
            if mime.startswith("text/"):
                return doc, ".txt"

        return None, ""

    async def _download_inbound_media(self, message: Any, chat_id: str) -> list[str]:
        """Download Telegram photo, voice note, audio, or supported document attachments."""
        from hermclaw.tools.media_utils import build_inbox_attachment_path

        target_obj, ext = self._pick_telegram_attachment(message)
        if target_obj is None:
            return []

        file_size = int(getattr(target_obj, "file_size", 0) or 0)
        if file_size > 25 * 1024 * 1024:
            logger.warning("telegram.inbound_media_too_large", chat_id=chat_id, bytes=file_size)
            return []

        try:
            tg_file = None
            get_file_fn = getattr(target_obj, "get_file", None)
            if callable(get_file_fn):
                tg_file = await get_file_fn()
            elif self._application is not None and getattr(getattr(self._application, "bot", None), "get_file", None):
                file_id = getattr(target_obj, "file_id", None)
                if file_id:
                    tg_file = await self._application.bot.get_file(file_id)
            if tg_file is None:
                return []

            dest = build_inbox_attachment_path("telegram", chat_id, ext, home_dir=hermclaw_home())

            dl_drive = getattr(tg_file, "download_to_drive", None)
            dl_bytes = getattr(tg_file, "download_as_bytearray", None)
            if callable(dl_drive):
                await dl_drive(custom_path=dest)
            elif callable(dl_bytes):
                raw_bytes = await dl_bytes()
                dest.write_bytes(bytes(raw_bytes))
            else:
                return []

            if dest.is_file():
                logger.info("telegram.inbound_media_saved", chat_id=chat_id, path=str(dest))
                return [str(dest.resolve())]
        except Exception as exc:
            logger.warning("telegram.inbound_media_download_failed", chat_id=chat_id, error=str(exc))
        return []

    async def _handle_update(self, update: Any, context: Any) -> None:
        message = getattr(update, "message", None) or getattr(update, "effective_message", None)
        if message is None:
            return
        raw_text = getattr(message, "text", None) or getattr(message, "caption", None)
        text = str(raw_text or "").strip()
        if text.startswith("/start"):
            if callable(getattr(message, "reply_text", None)):
                await message.reply_text(
                    "👋 Connected to Hermclaw! Send me any message or image to chat with your AI agent.\n"
                    "Useful commands: /new (fresh session), /status, /help"
                )
            return
        chat = getattr(update, "effective_chat", None) or getattr(message, "chat", None)
        if chat is None:
            return
        chat_id = str(chat.id)
        media_paths = await self._download_inbound_media(message, chat_id)
        if not text and not media_paths:
            return
        await self._emit(
            IncomingMessage(
                channel="telegram",
                external_user_id=chat_id,
                text=text,
                raw=update,
                media_paths=media_paths,
            )
        )

    async def _delete_webhook_best_effort(self) -> None:
        if self._application is None or getattr(self._application, "bot", None) is None:
            return
        delete_webhook = getattr(self._application.bot, "delete_webhook", None)
        if not callable(delete_webhook):
            return
        try:
            await delete_webhook(drop_pending_updates=False)
        except Exception as exc:
            if _looks_like_network_error(exc):
                logger.warning("telegram.delete_webhook_network_warning", error=str(exc))
            else:
                logger.debug("telegram.delete_webhook_skipped", error=str(exc))

    async def _call_start_polling(self, updater: Any, *, drop_pending_updates: bool) -> None:
        kwargs: dict[str, Any] = {}
        try:
            params = inspect.signature(updater.start_polling).parameters
        except (TypeError, ValueError):
            params = {}
        if "drop_pending_updates" in params:
            kwargs["drop_pending_updates"] = drop_pending_updates
        if "error_callback" in params:
            kwargs["error_callback"] = self._polling_error_callback
        await asyncio.wait_for(updater.start_polling(**kwargs), timeout=_UPDATER_START_TIMEOUT)

    def _polling_error_callback(self, error: Exception) -> None:
        if self._stopping:
            return
        if _looks_like_conflict(error):
            self._last_error = (
                "Telegram 409 Conflict: another bot/poller (for example hermes-agent or another Hermclaw instance) "
                "is currently polling this exact bot token."
            )
            self._connected = False
            logger.warning("telegram.polling_conflict", error=self._last_error)
            return
        if _looks_like_network_error(error):
            self._connected = False
            self._last_error = f"Telegram network interruption ({type(error).__name__}); reconnecting..."
            if self._reconnect_task is None or self._reconnect_task.done():
                try:
                    loop = asyncio.get_running_loop()
                    self._reconnect_task = loop.create_task(self._reconnect_polling_loop(error))
                except RuntimeError:
                    pass
            return
        self._last_error = f"Telegram polling error: {type(error).__name__}"
        logger.error("telegram.polling_error", error=str(error))

    async def _reconnect_polling_loop(self, initial_error: Exception) -> None:
        max_attempts = 8
        err = initial_error
        while not self._stopping and self._network_error_count < max_attempts:
            self._network_error_count += 1
            delay = min(5 * (2 ** (self._network_error_count - 1)), 60)
            logger.warning(
                "telegram.reconnecting",
                attempt=self._network_error_count,
                delay_s=delay,
                error=type(err).__name__,
            )
            await asyncio.sleep(delay)
            if self._stopping or self._application is None:
                return
            updater = getattr(self._application, "updater", None)
            if updater is None:
                return
            try:
                if getattr(updater, "running", False):
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(updater.stop(), timeout=_UPDATER_STOP_TIMEOUT)
                await self._call_start_polling(updater, drop_pending_updates=False)
                self._network_error_count = 0
                self._last_error = None
                self._connected = True
                logger.info("telegram.polling_resumed")
                return
            except Exception as retry_err:
                err = retry_err
                if _looks_like_conflict(retry_err):
                    self._last_error = "Telegram 409 Conflict during reconnect: another process is using this token."
                    self._connected = False
                    return
        self._last_error = f"Telegram reconnect exhausted ({type(err).__name__})"

    async def _polling_heartbeat_loop(self) -> None:
        while not self._stopping:
            await asyncio.sleep(_HEARTBEAT_INTERVAL_S)
            if self._stopping or self._application is None:
                return
            bot = getattr(self._application, "bot", None)
            if bot is None or not callable(getattr(bot, "get_me", None)):
                continue
            try:
                await asyncio.wait_for(bot.get_me(), timeout=15.0)
            except Exception as exc:
                if _looks_like_network_error(exc) and (self._reconnect_task is None or self._reconnect_task.done()):
                    self._polling_error_callback(exc)

    async def start(self) -> None:
        from telegram.ext import MessageHandler, filters

        self._stopping = False
        self._last_error = None
        self._network_error_count = 0

        custom_app = self._application is not None
        if self._application is None:
            self._application = await self._build_application_async()

        self._application.add_handler(
            MessageHandler(
                filters.TEXT | filters.PHOTO | filters.Document.ALL | filters.VOICE | filters.AUDIO,
                self._handle_update,
            )
        )

        # Resilient initialize() retry ladder (only retries network errors on real PTB Application)
        max_attempts = 1 if custom_app else 4
        for attempt in range(max_attempts):
            try:
                await asyncio.wait_for(self._application.initialize(), timeout=_INIT_TIMEOUT)
                break
            except Exception as init_err:
                if attempt >= max_attempts - 1 or not _looks_like_network_error(init_err):
                    raise
                delay = min(2 * (attempt + 1), 8)
                logger.warning("telegram.init_retry", attempt=attempt + 1, delay_s=delay, error=type(init_err).__name__)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self._application.shutdown(), timeout=5.0)
                await asyncio.sleep(delay)

        await self._application.start()
        updater = getattr(self._application, "updater", None)
        if self.mode == "polling" and updater is not None:
            if not custom_app:
                await self._delete_webhook_best_effort()
            await self._call_start_polling(updater, drop_pending_updates=False)
            if not custom_app:
                self._heartbeat_task = asyncio.create_task(self._polling_heartbeat_loop())

        self._connected = True
        logger.info("telegram.started", mode=self.mode)

    async def stop(self) -> None:
        self._stopping = True
        for task in (self._heartbeat_task, self._reconnect_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._heartbeat_task = None
        self._reconnect_task = None

        if self._application is None:
            self._connected = False
            return
        updater = getattr(self._application, "updater", None)
        if self.mode == "polling" and updater is not None and getattr(updater, "running", True):
            with contextlib.suppress(RuntimeError, asyncio.TimeoutError, Exception):
                await asyncio.wait_for(updater.stop(), timeout=_UPDATER_STOP_TIMEOUT)
        if getattr(self._application, "running", True):
            with contextlib.suppress(RuntimeError, Exception):
                await self._application.stop()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._application.shutdown(), timeout=10.0)
        for tr in self._fallback_transports:
            with contextlib.suppress(Exception):
                await tr.aclose()
        self._fallback_transports.clear()
        self._connected = False

    async def send_typing(self, chat_id: Any) -> None:
        if self._application is None:
            return
        bot = getattr(self._application, "bot", None)
        if bot is None or not callable(getattr(bot, "send_chat_action", None)):
            return
        with contextlib.suppress(Exception):
            await bot.send_chat_action(chat_id=normalize_telegram_chat_id(chat_id), action="typing")

    async def send_progress_handle(self, reply_to: str, initial_text: str) -> Optional[str]:
        if self._application is None:
            return None
        bot = getattr(self._application, "bot", None)
        send_fn = getattr(bot, "send_message", None)
        if not callable(send_fn):
            return None
        target = normalize_telegram_chat_id(reply_to)
        with contextlib.suppress(Exception):
            sent = await send_fn(chat_id=target, text=initial_text[:4000])
            msg_id = getattr(sent, "message_id", None)
            if msg_id is not None:
                return str(msg_id)
        return None

    async def update_progress_handle(self, reply_to: str, handle: str, text: str) -> bool:
        if self._application is None:
            return False
        bot = getattr(self._application, "bot", None)
        edit_fn = getattr(bot, "edit_message_text", None)
        if not callable(edit_fn):
            return False
        target = normalize_telegram_chat_id(reply_to)
        try:
            await edit_fn(chat_id=target, message_id=int(handle), text=text[:4000])
            return True
        except Exception:
            return False

    async def delete_progress_handle(self, reply_to: str, handle: str) -> None:
        if self._application is None:
            return
        bot = getattr(self._application, "bot", None)
        del_fn = getattr(bot, "delete_message", None)
        if callable(del_fn):
            target = normalize_telegram_chat_id(reply_to)
            with contextlib.suppress(Exception):
                await del_fn(chat_id=target, message_id=int(handle))

    async def send(self, message: OutgoingMessage) -> None:
        if self._application is None:
            raise RuntimeError("TelegramChannel.send() called before start()")
        bot = self._application.bot
        target = normalize_telegram_chat_id(message.reply_to)
        text = str(message.text or "")

        from hermclaw.tools.media_utils import IMAGE_EXTENSIONS, resolve_safe_media_file

        media_files: list[Path] = []
        for raw_p in getattr(message, "media_paths", None) or []:
            resolved = resolve_safe_media_file(raw_p, allow_svg=True)
            if resolved is not None:
                media_files.append(resolved)

        send_photo_fn = getattr(bot, "send_photo", None)
        send_doc_fn = getattr(bot, "send_document", None)
        if media_files and (callable(send_photo_fn) or callable(send_doc_fn)):
            clean_caption = text.strip()
            use_caption = bool(clean_caption and len(clean_caption) <= 1024)
            text_already_sent = False
            if clean_caption and not use_caption:
                for chunk in chunk_telegram_message(clean_caption, max_len=4096):
                    await bot.send_message(chat_id=target, text=chunk)
                text_already_sent = True

            for idx, mpath in enumerate(media_files):
                cap = clean_caption if (idx == 0 and use_caption and not text_already_sent) else None
                data = mpath.read_bytes()
                is_photo = mpath.suffix.lower() in IMAGE_EXTENSIONS and len(data) <= 10 * 1024 * 1024
                sent_ok = False
                if is_photo and callable(send_photo_fn):
                    try:
                        if callable(getattr(bot, "send_chat_action", None)):
                            with contextlib.suppress(Exception):
                                await bot.send_chat_action(chat_id=target, action="upload_photo")
                        await send_photo_fn(chat_id=target, photo=data, filename=mpath.name, caption=cap)
                        sent_ok = True
                    except Exception as exc:
                        logger.warning("telegram.send_photo_fallback_to_document", path=str(mpath), error=str(exc))
                if not sent_ok and callable(send_doc_fn):
                    await send_doc_fn(chat_id=target, document=data, filename=mpath.name, caption=cap)
                    sent_ok = True
                if sent_ok and cap is not None:
                    text_already_sent = True

            if text_already_sent or not clean_caption:
                return

        if text.strip():
            for chunk in chunk_telegram_message(text, max_len=4096):
                await bot.send_message(chat_id=target, text=chunk)

    def health(self) -> ChannelHealth:
        if self._last_error:
            return ChannelHealth(connected=False, detail=self._last_error)
        return ChannelHealth(connected=self._connected, detail=self.mode)
