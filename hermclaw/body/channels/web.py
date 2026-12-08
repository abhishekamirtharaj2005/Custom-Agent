"""Web channel: a minimal, self-contained chat widget served directly by
the gateway -- no external dependency beyond FastAPI, which the gateway
already requires. One WebSocket per browser tab; the FastAPI app is
constructor-injectable so the shared contract test can drive it entirely
in-process via an ASGI transport, no real socket required.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Optional

import structlog
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from hermclaw.body.channels.base import ChannelAdapter, ChannelHealth, IncomingMessage, OutgoingMessage

logger = structlog.get_logger(__name__)

_WIDGET_HTML = """\
<!doctype html>
<html><head><meta charset="utf-8"><title>Hermclaw</title>
<style>
body { font-family: system-ui, sans-serif; max-width: 640px; margin: 2rem auto; padding: 0 1rem; }
#log { border: 1px solid #ddd; border-radius: 8px; padding: 1rem; height: 60vh; overflow-y: auto; }
.msg { margin: 0.4rem 0; }
.user { color: #1a5fb4; } .agent { color: #1a1a1a; }
#row { display: flex; gap: 0.5rem; margin-top: 0.75rem; }
#input { flex: 1; padding: 0.5rem; }
</style></head>
<body>
<h3>Hermclaw</h3>
<div id="log"></div>
<div id="row"><input id="input" autofocus placeholder="Message Hermclaw..."/><button id="send">Send</button></div>
<script>
const log = document.getElementById('log');
const input = document.getElementById('input');
const ws = new WebSocket(`ws://${location.host}/ws`);
function append(cls, text) {
  const div = document.createElement('div');
  div.className = 'msg ' + cls;
  div.textContent = (cls === 'user' ? 'you: ' : 'hermclaw: ') + text;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}
ws.onmessage = (ev) => append('agent', ev.data);
function sendMsg() {
  const text = input.value.trim();
  if (!text) return;
  append('user', text);
  ws.send(text);
  input.value = '';
}
document.getElementById('send').onclick = sendMsg;
input.addEventListener('keydown', (e) => { if (e.key === 'Enter') sendMsg(); });
</script>
</body></html>
"""


class WebChannel(ChannelAdapter):
    def __init__(
        self,
        app: Optional[FastAPI] = None,
        *,
        token_provider: Optional[Any] = None,
    ) -> None:
        super().__init__()
        self.app = app if app is not None else FastAPI()
        self._connections: dict[str, WebSocket] = {}
        self._token_provider = token_provider
        self._started = False
        self._register_routes()

    def _register_routes(self) -> None:
        static_dir = Path(__file__).resolve().parent.parent.parent / "dashboard" / "static"
        index_file = static_dir / "index.html"

        if static_dir.exists():
            from fastapi.staticfiles import StaticFiles
            # Mount static assets if not already mounted
            if not any(route.path == "/static" for route in self.app.routes):
                self.app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @self.app.get("/")
        async def index() -> Any:
            if index_file.exists():
                from fastapi.responses import FileResponse
                return FileResponse(index_file)
            from fastapi.responses import HTMLResponse
            return HTMLResponse(_WIDGET_HTML)

        @self.app.websocket("/ws")
        async def ws_endpoint(websocket: WebSocket) -> None:
            import hmac
            import os
            from urllib.parse import urlparse

            # 1. CSWSH Origin check (disallow arbitrary remote web origins)
            origin = websocket.headers.get("origin")
            if origin:
                parsed_origin = urlparse(origin)
                host = (parsed_origin.hostname or "").lower()
                if host not in ("localhost", "127.0.0.1", "::1", "testserver"):
                    await websocket.close(code=1008)
                    return

            # 2. Enforce bearer/query token auth whenever configured or mounted in Gateway
            expected = None
            if callable(self._token_provider):
                expected = self._token_provider()
            else:
                expected = os.environ.get("HERMCLAW_GATEWAY_TOKEN")
            if expected:
                auth_hdr = websocket.headers.get("authorization", "")
                qp_token = websocket.query_params.get("token", "")
                hdr_ok = hmac.compare_digest(auth_hdr.encode("utf-8"), f"Bearer {expected}".encode("utf-8"))
                qp_ok = bool(qp_token) and hmac.compare_digest(qp_token.encode("utf-8"), expected.encode("utf-8"))
                if not (hdr_ok or qp_ok):
                    await websocket.close(code=1008)
                    return

            await websocket.accept()
            conn_id = str(uuid.uuid4())
            self._connections[conn_id] = websocket
            try:
                while True:
                    text = await websocket.receive_text()
                    await self._emit(IncomingMessage(channel="web", external_user_id=conn_id, text=text, raw=websocket))
            except WebSocketDisconnect:
                pass
            finally:
                self._connections.pop(conn_id, None)

    async def start(self) -> None:
        # Route registration already happened at construction time; the
        # gateway is what actually binds a socket and serves self.app
        # (see body/gateway.py), so "starting" here just flips the flag
        # the contract test and health() check against.
        self._started = True

    async def stop(self) -> None:
        self._started = False
        for conn_id, ws in list(self._connections.items()):
            try:
                await ws.close()
            except Exception:
                pass
            self._connections.pop(conn_id, None)

    async def send(self, message: OutgoingMessage) -> None:
        ws = self._connections.get(message.reply_to)
        if ws is None:
            logger.warning("web_channel.unknown_connection", reply_to=message.reply_to)
            return
        await ws.send_text(message.text)

    def health(self) -> ChannelHealth:
        return ChannelHealth(
            connected=self._started, detail=f"{len(self._connections)} open connection(s)" if self._started else "not started"
        )
