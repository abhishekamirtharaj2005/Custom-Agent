"""Live progress message streamer for messaging channels (Telegram, Discord, Slack)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from typing import Any, Optional

from hermclaw.body.channels.progress_format import format_tool_activity_label


class LiveChannelProgress:
    """Streams debounced tool execution progress into an editable chat message."""

    def __init__(
        self,
        adapter: Any,
        reply_to: str,
        *,
        min_interval_s: float = 1.6,
        max_lines: int = 5,
    ) -> None:
        self.adapter = adapter
        self.reply_to = str(reply_to)
        self.min_interval_s = max(0.25, float(min_interval_s))
        self.max_lines = max(2, int(max_lines))

        self._handle: Optional[str] = None
        self._lock = asyncio.Lock()
        self._flush_task: Optional[asyncio.Task[Any]] = None
        self._pending_tasks: set[asyncio.Task[Any]] = set()
        self._last_sent_at = 0.0
        self._last_rendered = ""
        self._closed = False
        self._steps: list[dict[str, Any]] = []
        self._index_by_call: dict[str, int] = {}

        send_fn = getattr(adapter, "send_progress_handle", None)
        upd_fn = getattr(adapter, "update_progress_handle", None)
        self.supported = callable(send_fn) and callable(upd_fn)

    def on_tool_event(self, ev: dict[str, Any]) -> None:
        """Receive a `tool_start` or `tool_end` event from `execute_tool_batch`."""
        if self._closed or not self.supported or not isinstance(ev, dict):
            return
        ev_type = str(ev.get("type") or "")
        if ev_type not in ("tool_start", "tool_end"):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._record_and_flush(ev))
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def _record_and_flush(self, ev: dict[str, Any]) -> None:
        async with self._lock:
            if self._closed:
                return
            ev_type = str(ev.get("type") or "")
            tool_name = str(ev.get("tool") or "tool")
            call_id = str(ev.get("tool_call_id") or "")
            args = ev.get("arguments") if isinstance(ev.get("arguments"), dict) else {}

            if ev_type == "tool_start":
                label = format_tool_activity_label(tool_name, args)
                idx = len(self._steps)
                self._steps.append({"status": "running", "label": label})
                if call_id:
                    self._index_by_call[call_id] = idx
            elif ev_type == "tool_end":
                idx = self._index_by_call.get(call_id, -1)
                if idx < 0:
                    # Locate latest running entry matching tool_name
                    for i in range(len(self._steps) - 1, -1, -1):
                        if self._steps[i]["status"] == "running":
                            idx = i
                            break
                ok = bool(ev.get("ok", True))
                elapsed_ms = ev.get("elapsed_ms")
                suffix = f" ({round(float(elapsed_ms) / 1000, 1)}s)" if isinstance(elapsed_ms, (int, float)) and elapsed_ms >= 500 else ""
                status = "done" if ok else "failed"
                if idx >= 0:
                    self._steps[idx]["status"] = status
                    self._steps[idx]["suffix"] = suffix
                else:
                    self._steps.append({"status": status, "label": format_tool_activity_label(tool_name, args), "suffix": suffix})

            await self._flush_locked(force=self._handle is None)

    def _render_text(self) -> str:
        if not self._steps:
            return ""
        icons = {"running": "⏳", "done": "✅", "failed": "❌"}
        visible = self._steps[-self.max_lines :]
        omitted = len(self._steps) - len(visible)
        lines = ["🔄 Working on your request..."]
        if omitted > 0:
            lines.append(f"• ... ({omitted} earlier step{'s' if omitted != 1 else ''})")
        for step in visible:
            icon = icons.get(step.get("status", "running"), "•")
            lines.append(f"{icon} {step['label']}{step.get('suffix', '')}")
        return "\n".join(lines)

    async def _flush_locked(self, *, force: bool = False) -> None:
        if self._closed:
            return
        rendered = self._render_text()
        if not rendered or rendered == self._last_rendered:
            return
        now = time.monotonic()
        elapsed = now - self._last_sent_at
        if not force and self._handle is not None and elapsed < self.min_interval_s:
            delay = max(0.05, self.min_interval_s - elapsed)
            if self._flush_task is None or self._flush_task.done():
                self._flush_task = asyncio.create_task(self._delayed_flush(delay))
            return

        if self._flush_task is not None and not self._flush_task.done():
            self._flush_task.cancel()
            self._flush_task = None

        if self._handle is None:
            with contextlib.suppress(Exception):
                self._handle = await self.adapter.send_progress_handle(self.reply_to, rendered)
                if self._handle is not None:
                    self._last_sent_at = time.monotonic()
                    self._last_rendered = rendered
        else:
            with contextlib.suppress(Exception):
                updated = await self.adapter.update_progress_handle(self.reply_to, self._handle, rendered)
                if updated:
                    self._last_sent_at = time.monotonic()
                    self._last_rendered = rendered

    async def _delayed_flush(self, delay: float) -> None:
        await asyncio.sleep(delay)
        async with self._lock:
            await self._flush_locked(force=True)

    async def cleanup(self) -> None:
        """Stop pending updates and remove the temporary progress bubble before sending the final reply."""
        self._closed = True
        if self._flush_task is not None and not self._flush_task.done():
            self._flush_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._flush_task
            self._flush_task = None
        for t in list(self._pending_tasks):
            if not t.done():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(t, timeout=1.0)
        async with self._lock:
            handle = self._handle
            self._handle = None
            if handle is not None:
                del_fn = getattr(self.adapter, "delete_progress_handle", None)
                if callable(del_fn):
                    with contextlib.suppress(Exception):
                        await del_fn(self.reply_to, handle)


async def run_turn_with_channel_progress(
    agent: Any,
    adapter: Any,
    *,
    session_id: str,
    prompt_text: str,
    reply_to: Any,
    execution_context: Any,
    min_interval_s: float = 1.6,
) -> Any:
    """Run an agent turn with typing keepalive and live editable channel progress."""
    send_typing = getattr(adapter, "send_typing", None)

    async def _send_typing_once() -> None:
        if callable(send_typing):
            with contextlib.suppress(Exception):
                await send_typing(reply_to)

    async def _typing_keepalive() -> None:
        while True:
            await asyncio.sleep(4.2)
            await _send_typing_once()

    await _send_typing_once()
    typing_task = asyncio.create_task(_typing_keepalive()) if callable(send_typing) else None
    progress = LiveChannelProgress(adapter, str(reply_to), min_interval_s=min_interval_s)

    run_kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(agent.run_turn).parameters
    except (TypeError, ValueError):
        params = {}
    if "execution_context" in params:
        run_kwargs["execution_context"] = execution_context
    if progress.supported and "on_tool_event" in params:
        run_kwargs["on_tool_event"] = progress.on_tool_event

    try:
        return await agent.run_turn(session_id, prompt_text, **run_kwargs)
    finally:
        await progress.cleanup()
        if typing_task is not None and not typing_task.done():
            typing_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await typing_task
