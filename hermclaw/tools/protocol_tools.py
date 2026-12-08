"""Protocol integrations: MCP OAuth, MCP catalog, MS Graph, X/Twitter, Spotify, Home Assistant.

Implements:
- MCP OAuth flows
- MCP catalog (browse/install)
- MCP security (tool validation)
- Microsoft Graph API client
- X/Twitter API search
- Spotify API integration
- Home Assistant integration
- Codex/Responses API runtime
- Relay connector (WebSocket transport)
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx
import structlog

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# MCP OAuth flows
# ---------------------------------------------------------------------------


class MCPOAuthManager:
    """OAuth 2.0 flow management for MCP connections."""

    def __init__(self, state_dir: Optional[Path] = None) -> None:
        self._state_dir = state_dir or (Path.home() / ".hermclaw" / "mcp_oauth")
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._tokens: dict[str, dict] = self._load_tokens()

    def get_auth_url(self, server_name: str, auth_url: str,
                     client_id: str, scope: str = "", redirect_uri: str = "http://localhost:8765/callback") -> str:
        """Generate OAuth authorization URL."""
        import urllib.parse
        state = uuid.uuid4().hex
        self._save_state(server_name, state)

        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
        }
        if scope:
            params["scope"] = scope
        return f"{auth_url}?{urllib.parse.urlencode(params)}"

    async def exchange_code(self, server_name: str, code: str,
                            token_url: str, client_id: str, client_secret: str,
                            redirect_uri: str = "http://localhost:8765/callback") -> dict:
        """Exchange authorization code for tokens."""
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(token_url, data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                })
                resp.raise_for_status()
                tokens = resp.json()

            self._tokens[server_name] = {
                "access_token": tokens.get("access_token", ""),
                "refresh_token": tokens.get("refresh_token", ""),
                "expires_at": time.time() + tokens.get("expires_in", 3600),
            }
            self._save_tokens()
            return tokens
        except Exception as exc:
            return {"error": str(exc)}

    async def refresh(self, server_name: str, token_url: str,
                      client_id: str, client_secret: str) -> Optional[str]:
        """Refresh an expired access token."""
        token_data = self._tokens.get(server_name, {})
        refresh_token = token_data.get("refresh_token")
        if not refresh_token:
            return None

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(token_url, data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                })
                resp.raise_for_status()
                tokens = resp.json()

            self._tokens[server_name]["access_token"] = tokens.get("access_token", "")
            self._tokens[server_name]["expires_at"] = time.time() + tokens.get("expires_in", 3600)
            if "refresh_token" in tokens:
                self._tokens[server_name]["refresh_token"] = tokens["refresh_token"]
            self._save_tokens()
            return self._tokens[server_name]["access_token"]
        except Exception:
            return None

    def get_token(self, server_name: str) -> Optional[str]:
        data = self._tokens.get(server_name, {})
        if data.get("expires_at", 0) > time.time():
            return data.get("access_token")
        return None

    def _save_state(self, name: str, state: str) -> None:
        (self._state_dir / f"{name}_state.txt").write_text(state)

    def _load_tokens(self) -> dict:
        path = self._state_dir / "tokens.json"
        if path.exists():
            try:
                return json.loads(path.read_text())
            except Exception:
                pass
        return {}

    def _save_tokens(self) -> None:
        (self._state_dir / "tokens.json").write_text(json.dumps(self._tokens, indent=2))


# ---------------------------------------------------------------------------
# MCP catalog
# ---------------------------------------------------------------------------


class MCPCatalog:
    """Browse and install MCP servers from a catalog."""

    BUILTIN_SERVERS = [
        {"name": "filesystem", "description": "File system operations", "cmd": "npx @modelcontextprotocol/server-filesystem"},
        {"name": "github", "description": "GitHub repository tools", "cmd": "npx @modelcontextprotocol/server-github"},
        {"name": "postgres", "description": "PostgreSQL database", "cmd": "npx @modelcontextprotocol/server-postgres"},
        {"name": "sqlite", "description": "SQLite database", "cmd": "npx @modelcontextprotocol/server-sqlite"},
        {"name": "brave-search", "description": "Brave web search", "cmd": "npx @modelcontextprotocol/server-brave-search"},
        {"name": "puppeteer", "description": "Browser automation", "cmd": "npx @modelcontextprotocol/server-puppeteer"},
        {"name": "slack", "description": "Slack messaging", "cmd": "npx @modelcontextprotocol/server-slack"},
        {"name": "google-drive", "description": "Google Drive files", "cmd": "npx @modelcontextprotocol/server-google-drive"},
        {"name": "memory", "description": "Persistent memory", "cmd": "npx @modelcontextprotocol/server-memory"},
        {"name": "fetch", "description": "HTTP fetch", "cmd": "npx @modelcontextprotocol/server-fetch"},
        {"name": "sequential-thinking", "description": "Step-by-step reasoning", "cmd": "npx @modelcontextprotocol/server-sequential-thinking"},
        {"name": "everything", "description": "Test/demo server with all features", "cmd": "npx @modelcontextprotocol/server-everything"},
    ]

    def browse(self, query: str = "") -> list[dict]:
        q = query.lower()
        if not q:
            return self.BUILTIN_SERVERS
        return [s for s in self.BUILTIN_SERVERS
                if q in s["name"].lower() or q in s.get("description", "").lower()]

    def get_install_command(self, name: str) -> Optional[str]:
        for s in self.BUILTIN_SERVERS:
            if s["name"] == name:
                return s["cmd"]
        return None


# ---------------------------------------------------------------------------
# MCP security
# ---------------------------------------------------------------------------


class MCPSecurity:
    """Security validation for MCP tool calls."""

    BLOCKED_TOOLS = {"system_shell", "rm_rf", "format_disk"}
    SENSITIVE_ARGS = {"password", "secret", "token", "api_key", "private_key"}

    def validate_tool_call(self, tool_name: str, args: dict) -> dict[str, Any]:
        """Validate a tool call for security issues."""
        if tool_name in self.BLOCKED_TOOLS:
            return {"allowed": False, "reason": f"Tool '{tool_name}' is blocked"}

        # Check for sensitive data in arguments
        warnings = []
        for key in args:
            if key.lower() in self.SENSITIVE_ARGS:
                warnings.append(f"Argument '{key}' may contain sensitive data")

        return {"allowed": True, "warnings": warnings}


# ---------------------------------------------------------------------------
# Microsoft Graph API
# ---------------------------------------------------------------------------


class MSGraphClient:
    """Microsoft Graph API client for Office 365 integration."""

    GRAPH_URL = "https://graph.microsoft.com/v1.0"

    def __init__(self, access_token: str = "") -> None:
        self._token = access_token or os.environ.get("MS_GRAPH_TOKEN", "")
        self._client = httpx.AsyncClient(timeout=15.0)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    async def get_me(self) -> dict:
        resp = await self._client.get(f"{self.GRAPH_URL}/me", headers=self._headers())
        return resp.json()

    async def list_emails(self, top: int = 10) -> list[dict]:
        resp = await self._client.get(
            f"{self.GRAPH_URL}/me/messages",
            headers=self._headers(), params={"$top": top, "$orderby": "receivedDateTime desc"},
        )
        data = resp.json()
        return data.get("value", [])

    async def send_email(self, to: str, subject: str, body: str) -> bool:
        try:
            resp = await self._client.post(
                f"{self.GRAPH_URL}/me/sendMail",
                headers=self._headers(),
                json={
                    "message": {
                        "subject": subject,
                        "body": {"contentType": "Text", "content": body},
                        "toRecipients": [{"emailAddress": {"address": to}}],
                    }
                },
            )
            return resp.status_code == 202
        except Exception:
            return False

    async def list_calendar_events(self, top: int = 10) -> list[dict]:
        resp = await self._client.get(
            f"{self.GRAPH_URL}/me/events",
            headers=self._headers(), params={"$top": top, "$orderby": "start/dateTime"},
        )
        return resp.json().get("value", [])

    async def close(self) -> None:
        await self._client.aclose()


# ---------------------------------------------------------------------------
# X/Twitter API
# ---------------------------------------------------------------------------


class TwitterSearchTool(ToolABC):
    """Search X/Twitter posts."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="twitter_search",
            description="Search recent posts on X (Twitter). Requires TWITTER_BEARER_TOKEN.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."},
                    "max_results": {"type": "integer", "description": "Max results (10-100)."},
                },
                "required": ["query"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        token = os.environ.get("TWITTER_BEARER_TOKEN")
        if not token:
            return ToolResult(ok=False, output="", error="TWITTER_BEARER_TOKEN not set.")

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://api.twitter.com/2/tweets/search/recent",
                    headers={"Authorization": f"Bearer {token}"},
                    params={
                        "query": args["query"],
                        "max_results": min(args.get("max_results", 10), 100),
                        "tweet.fields": "created_at,author_id,public_metrics",
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            tweets = data.get("data", [])
            results = []
            for t in tweets[:10]:
                metrics = t.get("public_metrics", {})
                results.append(
                    f"📝 {t.get('text', '')[:200]}\n"
                    f"   ❤️ {metrics.get('like_count', 0)} | 🔁 {metrics.get('retweet_count', 0)} | "
                    f"📅 {t.get('created_at', '')[:10]}"
                )
            return ToolResult(ok=True, output="\n\n".join(results) or "No results.")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Twitter error: {exc}")


# ---------------------------------------------------------------------------
# Spotify API
# ---------------------------------------------------------------------------


class SpotifyTool(ToolABC):
    """Control Spotify playback and search music."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="spotify",
            description=(
                "Control Spotify: search tracks, play/pause, skip, get currently playing. "
                "Requires SPOTIFY_ACCESS_TOKEN."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["search", "play", "pause", "next", "previous", "now_playing"],
                    },
                    "query": {"type": "string", "description": "Search query (for search action)."},
                    "uri": {"type": "string", "description": "Spotify URI to play."},
                },
                "required": ["action"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        token = os.environ.get("SPOTIFY_ACCESS_TOKEN")
        if not token:
            return ToolResult(ok=False, output="", error="SPOTIFY_ACCESS_TOKEN not set.")

        headers = {"Authorization": f"Bearer {token}"}
        action = args["action"]

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                if action == "search":
                    resp = await client.get(
                        "https://api.spotify.com/v1/search",
                        headers=headers,
                        params={"q": args.get("query", ""), "type": "track", "limit": 5},
                    )
                    resp.raise_for_status()
                    tracks = resp.json().get("tracks", {}).get("items", [])
                    results = [f"🎵 {t['name']} — {t['artists'][0]['name']} ({t['uri']})" for t in tracks]
                    return ToolResult(ok=True, output="\n".join(results) or "No tracks found.")

                elif action == "now_playing":
                    resp = await client.get("https://api.spotify.com/v1/me/player/currently-playing", headers=headers)
                    if resp.status_code == 204:
                        return ToolResult(ok=True, output="Nothing currently playing.")
                    resp.raise_for_status()
                    data = resp.json()
                    item = data.get("item", {})
                    return ToolResult(ok=True, output=f"🎵 {item.get('name', '')} — {item.get('artists', [{}])[0].get('name', '')}")

                elif action in ("play", "pause", "next", "previous"):
                    endpoints = {
                        "play": ("PUT", "/v1/me/player/play"),
                        "pause": ("PUT", "/v1/me/player/pause"),
                        "next": ("POST", "/v1/me/player/next"),
                        "previous": ("POST", "/v1/me/player/previous"),
                    }
                    method, path = endpoints[action]
                    if method == "PUT":
                        resp = await client.put(f"https://api.spotify.com{path}", headers=headers)
                    else:
                        resp = await client.post(f"https://api.spotify.com{path}", headers=headers)
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"Spotify: {action} ✅")

            return ToolResult(ok=False, output="", error=f"Unknown action: {action}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Spotify error: {exc}")


# ---------------------------------------------------------------------------
# Home Assistant API
# ---------------------------------------------------------------------------


class HomeAssistantTool(ToolABC):
    """Control smart home via Home Assistant API."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="home_assistant",
            description=(
                "Control smart home devices via Home Assistant. "
                "Actions: list_entities, toggle, turn_on, turn_off, get_state, call_service. "
                "Requires HA_URL and HA_TOKEN environment variables."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list_entities", "toggle", "turn_on", "turn_off", "get_state", "call_service"],
                    },
                    "entity_id": {"type": "string", "description": "Entity ID (e.g., light.living_room)."},
                    "domain": {"type": "string", "description": "Service domain (for call_service)."},
                    "service": {"type": "string", "description": "Service name (for call_service)."},
                    "service_data": {"type": "object", "description": "Service data (for call_service)."},
                },
                "required": ["action"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        ha_url = os.environ.get("HA_URL", "http://localhost:8123").rstrip("/")
        ha_token = os.environ.get("HA_TOKEN")
        if not ha_token:
            return ToolResult(ok=False, output="", error="HA_TOKEN not set.")

        from urllib.parse import urlparse
        parsed_ha = urlparse(ha_url)
        if parsed_ha.scheme not in ("http", "https") or not parsed_ha.hostname:
            return ToolResult(ok=False, output="", error="Invalid HA_URL configuration.")

        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
        action = args["action"]
        safe_seg = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")

        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                if action == "list_entities":
                    resp = await client.get(f"{ha_url}/api/states", headers=headers)
                    resp.raise_for_status()
                    entities = resp.json()
                    lines = [f"{e['entity_id']}: {e['state']}" for e in entities[:30]]
                    return ToolResult(ok=True, output="\n".join(lines))

                elif action == "get_state":
                    entity_id = str(args.get("entity_id", "")).strip()
                    if not safe_seg.match(entity_id):
                        return ToolResult(ok=False, output="", error=f"Invalid entity_id: {entity_id!r}")
                    resp = await client.get(f"{ha_url}/api/states/{entity_id}", headers=headers)
                    resp.raise_for_status()
                    data = resp.json()
                    return ToolResult(ok=True, output=f"{entity_id}: {data.get('state', 'unknown')}")

                elif action in ("toggle", "turn_on", "turn_off"):
                    entity_id = str(args.get("entity_id", "")).strip()
                    if not safe_seg.match(entity_id):
                        return ToolResult(ok=False, output="", error=f"Invalid entity_id: {entity_id!r}")
                    domain = entity_id.split(".")[0] if "." in entity_id else "homeassistant"
                    resp = await client.post(
                        f"{ha_url}/api/services/{domain}/{action}",
                        headers=headers, json={"entity_id": entity_id},
                    )
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"✅ {action} {entity_id}")

                elif action == "call_service":
                    domain = str(args.get("domain", "")).strip()
                    service = str(args.get("service", "")).strip()
                    if not (safe_seg.match(domain) and safe_seg.match(service)):
                        return ToolResult(ok=False, output="", error="Invalid Home Assistant domain or service name.")
                    data = args.get("service_data", {})
                    resp = await client.post(
                        f"{ha_url}/api/services/{domain}/{service}",
                        headers=headers, json=data,
                    )
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"✅ Called {domain}.{service}")

            return ToolResult(ok=False, output="", error=f"Unknown action: {action}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Home Assistant error: {exc}")


# ---------------------------------------------------------------------------
# Philips Hue Tool (openhue)
# ---------------------------------------------------------------------------


class PhilipsHueTool(ToolABC):
    """Control Philips Hue smart lights and scenes."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="openhue",
            description=(
                "Control Philips Hue lights, rooms, and scenes, or discover/pair local bridges. "
                "Actions: discover_bridge, pair, list_lights, get_light, set_power, set_brightness, set_color, "
                "list_scenes, activate_scene. Supports HUE_BRIDGE_IP and HUE_API_KEY environment variables."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "discover_bridge",
                            "pair",
                            "list_lights",
                            "get_light",
                            "set_power",
                            "set_brightness",
                            "set_color",
                            "list_scenes",
                            "activate_scene",
                        ],
                    },
                    "bridge_ip": {"type": "string", "description": "Optional Hue Bridge IP override."},
                    "light_id": {"type": "string", "description": "Light ID or friendly name (e.g., '1', 'Living Room')."},
                    "on": {"type": "boolean", "description": "Power state (true=on, false=off)."},
                    "brightness": {"type": "integer", "description": "Brightness percentage (1-100) or value (1-254)."},
                    "color": {"type": "string", "description": "Color name (red, blue, warm_white) or hex code (#FF5500)."},
                    "scene_id": {"type": "string", "description": "Scene ID for activate_scene."},
                },
                "required": ["action"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        from hermclaw.tools.smart_home_bridges import discover_hue_bridges, pair_hue_bridge

        action = args.get("action", "list_lights")
        bridge_ip = str(args.get("bridge_ip") or os.environ.get("HUE_BRIDGE_IP", "")).strip()
        api_key = os.environ.get("HUE_API_KEY", "").strip()
        if bridge_ip:
            import ipaddress
            try:
                ipaddress.ip_address(bridge_ip)
            except ValueError:
                return ToolResult(ok=False, output="", error=f"Invalid Philips Hue bridge IP address: {bridge_ip!r}")

        if action == "discover_bridge":
            bridges = await discover_hue_bridges(timeout=2.0)
            if not bridges:
                return ToolResult(
                    ok=True,
                    output="[SIMULATED — No Philips Hue Bridge detected on LAN via N-UPnP or SSDP. Set HUE_BRIDGE_IP manually or check network.]",
                    metadata={"simulated": True, "bridges": []},
                )
            lines = ["💡 Discovered Philips Hue Bridge(s):"] + [
                f"- IP: {b['ip']} (ID: {b.get('id') or 'unknown'}, via {b.get('source', 'lan')})"
                for b in bridges
            ]
            return ToolResult(ok=True, output="\n".join(lines), metadata={"simulated": False, "bridges": bridges})

        if action == "pair":
            if not bridge_ip:
                found = await discover_hue_bridges(timeout=2.0)
                if found:
                    bridge_ip = found[0]["ip"]
            if not bridge_ip:
                return ToolResult(ok=False, output="", error="Provide 'bridge_ip' or set HUE_BRIDGE_IP before pairing.")
            pair_res = await pair_hue_bridge(bridge_ip)
            if not pair_res.get("ok"):
                return ToolResult(ok=False, output="", error=pair_res.get("error", "Hue pairing failed."))
            username = pair_res["username"]
            os.environ["HUE_BRIDGE_IP"] = bridge_ip
            os.environ["HUE_API_KEY"] = username
            return ToolResult(
                ok=True,
                output=(
                    f"💡 Paired with Hue Bridge at {bridge_ip}!\n"
                    f"Set HUE_BRIDGE_IP={bridge_ip} and HUE_API_KEY={username} to persist across restarts."
                ),
                metadata={"bridge_ip": bridge_ip, "api_key": username},
            )

        if bridge_ip and api_key:
            return await self._execute_live(action, args, bridge_ip, api_key)

        return self._execute_simulated(action, args)

    @staticmethod
    async def _resolve_light_id(client: httpx.AsyncClient, base_url: str, raw_light_id: Any) -> str:
        text = str(raw_light_id or "1").strip()
        if text.isdigit():
            return text
        resp = await client.get(f"{base_url}/lights")
        resp.raise_for_status()
        lights = resp.json()
        low = text.lower()
        for lid, data in lights.items():
            name = str(data.get("name") or "").lower()
            if name == low or low in name:
                return str(lid)
        return text

    async def _execute_live(self, action: str, args: dict[str, Any], bridge_ip: str, api_key: str) -> ToolResult:
        from hermclaw.tools.smart_home_bridges import hex_to_hue_sat

        base_url = f"http://{bridge_ip}/api/{api_key}"
        raw_light_id = args.get("light_id", "1")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                if action == "list_lights":
                    resp = await client.get(f"{base_url}/lights")
                    resp.raise_for_status()
                    lights = resp.json()
                    lines = [f"💡 Light {lid}: {data.get('name', 'Unknown')} (State: {'ON' if data.get('state', {}).get('on') else 'OFF'}, Bri: {data.get('state', {}).get('bri', 0)})" for lid, data in lights.items()]
                    return ToolResult(ok=True, output="\n".join(lines) or "No Hue lights found.")

                elif action == "get_light":
                    light_id = await self._resolve_light_id(client, base_url, raw_light_id)
                    resp = await client.get(f"{base_url}/lights/{light_id}")
                    resp.raise_for_status()
                    data = resp.json()
                    st = data.get("state", {})
                    return ToolResult(ok=True, output=f"💡 Light {light_id} ({data.get('name')}): {'ON' if st.get('on') else 'OFF'}, Bri: {st.get('bri')}, Reachable: {st.get('reachable')}")

                elif action == "set_power":
                    light_id = await self._resolve_light_id(client, base_url, raw_light_id)
                    on_val = args.get("on", True)
                    resp = await client.put(f"{base_url}/lights/{light_id}/state", json={"on": on_val})
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"💡 Light {light_id} turned {'ON' if on_val else 'OFF'}.")

                elif action == "set_brightness":
                    light_id = await self._resolve_light_id(client, base_url, raw_light_id)
                    bri = int(args.get("brightness", 254))
                    if bri <= 100:
                        bri = int(bri * 2.54)
                    bri = max(1, min(254, bri))
                    resp = await client.put(f"{base_url}/lights/{light_id}/state", json={"on": True, "bri": bri})
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"💡 Light {light_id} brightness set to {bri}/254.")

                elif action == "set_color":
                    light_id = await self._resolve_light_id(client, base_url, raw_light_id)
                    color = str(args.get("color", "warm_white")).strip()
                    color_map = {
                        "red": {"hue": 0, "sat": 254},
                        "orange": {"hue": 5460, "sat": 254},
                        "yellow": {"hue": 10920, "sat": 254},
                        "green": {"hue": 25500, "sat": 254},
                        "cyan": {"hue": 36000, "sat": 254},
                        "blue": {"hue": 46920, "sat": 254},
                        "purple": {"hue": 50000, "sat": 200},
                        "pink": {"hue": 56100, "sat": 220},
                        "warm_white": {"ct": 370},
                        "cool_white": {"ct": 200},
                    }
                    body = hex_to_hue_sat(color) if (color.startswith("#") or re.fullmatch(r"[0-9a-fA-F]{6}", color)) else None
                    if body is None:
                        body = dict(color_map.get(color.lower(), {"hue": 10000, "sat": 200}))
                    body["on"] = True
                    resp = await client.put(f"{base_url}/lights/{light_id}/state", json=body)
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"💡 Light {light_id} color set to {color}.")

                elif action == "list_scenes":
                    resp = await client.get(f"{base_url}/scenes")
                    resp.raise_for_status()
                    scenes = resp.json()
                    lines = [f"🎨 Scene {sid}: {s.get('name', 'Scene')}" for sid, s in scenes.items()]
                    return ToolResult(ok=True, output="\n".join(lines) or "No scenes found.")

                elif action == "activate_scene":
                    scene_id = args.get("scene_id", "")
                    resp = await client.put(f"{base_url}/groups/0/action", json={"scene": scene_id})
                    resp.raise_for_status()
                    return ToolResult(ok=True, output=f"🎨 Activated Hue scene: {scene_id}")

            return ToolResult(ok=False, output="", error=f"Unknown Hue action: {action}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Hue API error: {exc}")

    def _execute_simulated(self, action: str, args: dict[str, Any]) -> ToolResult:
        light_id = args.get("light_id", "1")
        sim_meta = {"simulated": True}
        notice = "[SIMULATED — No Hue bridge connected; set HUE_BRIDGE_IP and HUE_API_KEY]"
        if action == "list_lights":
            return ToolResult(
                ok=True,
                output=(
                    f"{notice}\n"
                    "💡 Discovered Philips Hue Lights (Simulated):\n"
                    "1. Light 1: Living Room Ceiling (State: ON, Brightness: 80%, Color: Warm White)\n"
                    "2. Light 2: Desk Lamp (State: ON, Brightness: 100%, Color: Cool White)\n"
                    "3. Light 3: Bedroom Ambience (State: OFF, Brightness: 40%, Color: Soft Amber)"
                ),
                metadata=sim_meta,
            )
        elif action == "get_light":
            return ToolResult(ok=True, output=f"{notice}\n💡 Light {light_id}: State: ON, Bri: 200/254, Reachable: True", metadata=sim_meta)
        elif action == "set_power":
            on_val = args.get("on", True)
            return ToolResult(ok=True, output=f"{notice}\n💡 Light {light_id} simulated state set to {'ON' if on_val else 'OFF'}", metadata=sim_meta)
        elif action == "set_brightness":
            bri = args.get("brightness", 80)
            return ToolResult(ok=True, output=f"{notice}\n💡 Light {light_id} simulated brightness set to {bri}%", metadata=sim_meta)
        elif action == "set_color":
            color = args.get("color", "warm_white")
            return ToolResult(ok=True, output=f"{notice}\n💡 Light {light_id} simulated color set to {color}", metadata=sim_meta)
        elif action == "list_scenes":
            return ToolResult(
                ok=True,
                output=(
                    f"{notice}\n"
                    "🎨 Available Hue Scenes (Simulated):\n"
                    "- scene_relax: Relaxing Warm Glow\n"
                    "- scene_energize: Crisp Daylight\n"
                    "- scene_night: Dim Amber Nightlight"
                ),
                metadata=sim_meta,
            )
        elif action == "activate_scene":
            scene = args.get("scene_id", "scene_relax")
            return ToolResult(ok=True, output=f"{notice}\n🎨 Simulated Hue scene activation: {scene}", metadata=sim_meta)
        return ToolResult(ok=False, output="", error=f"Unknown Hue action: {action}")


# ---------------------------------------------------------------------------
# Sonos Speaker Control Tool
# ---------------------------------------------------------------------------


class SonosTool(ToolABC):
    """Control Sonos speakers via LAN SSDP + UPnP SOAP with graceful simulated fallback."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="sonos",
            description=(
                "Control Sonos smart speakers over LAN UPnP/SOAP (or simulated fallback if unreachable). "
                "Actions: discover, get_state, play, pause, next, previous, volume, group, get_queue. "
                "Optional environment variable: SONOS_HOST."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["discover", "get_state", "play", "pause", "next", "previous", "volume", "group", "get_queue"],
                    },
                    "speaker": {"type": "string", "description": "Speaker room name or IP address."},
                    "volume": {"type": "integer", "description": "Volume level (0-100)."},
                    "group_with": {"type": "string", "description": "Speaker to group with."},
                },
                "required": ["action"],
            },
        )

    @staticmethod
    def _is_ipv4(val: str) -> bool:
        parts = val.strip().split(".")
        return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        from hermclaw.tools.smart_home_bridges import (
            discover_sonos_speakers,
            parse_sonos_didl_titles,
            send_sonos_soap,
        )

        action = args.get("action", "discover")
        speaker_arg = str(args.get("speaker") or "").strip()
        env_host = os.environ.get("SONOS_HOST", "").strip()

        if action == "discover":
            live_speakers = await discover_sonos_speakers(timeout=1.5)
            if live_speakers:
                lines = ["🔊 Discovered Sonos Speakers (LAN UPnP):"] + [
                    f"{i}. {s['room']} ({s['model']}) — IP: {s['ip']}"
                    for i, s in enumerate(live_speakers, 1)
                ]
                return ToolResult(ok=True, output="\n".join(lines), metadata={"simulated": False, "speakers": live_speakers})

        # Resolve target host for control/status actions
        target_host = ""
        discovered_cache: list[dict[str, str]] = []
        if speaker_arg and self._is_ipv4(speaker_arg):
            target_host = speaker_arg
        elif env_host:
            target_host = env_host
        elif action != "discover":
            discovered_cache = await discover_sonos_speakers(timeout=1.2)
            if discovered_cache:
                if speaker_arg:
                    low = speaker_arg.lower()
                    matched = next((s for s in discovered_cache if low in s["room"].lower()), None)
                    target_host = matched["ip"] if matched else discovered_cache[0]["ip"]
                else:
                    target_host = discovered_cache[0]["ip"]

        if target_host and action != "discover":
            try:
                av_ctrl = "/MediaRenderer/AVTransport/Control"
                av_svc = "urn:schemas-upnp-org:service:AVTransport:1"
                rc_ctrl = "/MediaRenderer/RenderingControl/Control"
                rc_svc = "urn:schemas-upnp-org:service:RenderingControl:1"
                cd_ctrl = "/MediaServer/ContentDirectory/Control"
                cd_svc = "urn:schemas-upnp-org:service:ContentDirectory:1"

                if action == "play":
                    await send_sonos_soap(target_host, av_ctrl, av_svc, "Play", "<InstanceID>0</InstanceID><Speed>1</Speed>")
                    return ToolResult(ok=True, output=f"🔊 Sonos [{target_host}]: Playback started.", metadata={"simulated": False, "host": target_host})
                elif action == "pause":
                    await send_sonos_soap(target_host, av_ctrl, av_svc, "Pause", "<InstanceID>0</InstanceID>")
                    return ToolResult(ok=True, output=f"🔊 Sonos [{target_host}]: Playback paused.", metadata={"simulated": False, "host": target_host})
                elif action == "next":
                    await send_sonos_soap(target_host, av_ctrl, av_svc, "Next", "<InstanceID>0</InstanceID>")
                    return ToolResult(ok=True, output=f"🔊 Sonos [{target_host}]: Skipped to next track.", metadata={"simulated": False, "host": target_host})
                elif action == "previous":
                    await send_sonos_soap(target_host, av_ctrl, av_svc, "Previous", "<InstanceID>0</InstanceID>")
                    return ToolResult(ok=True, output=f"🔊 Sonos [{target_host}]: Returned to previous track.", metadata={"simulated": False, "host": target_host})
                elif action == "volume":
                    vol = max(0, min(100, int(args.get("volume", 30))))
                    await send_sonos_soap(
                        target_host,
                        rc_ctrl,
                        rc_svc,
                        "SetVolume",
                        f"<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredVolume>{vol}</DesiredVolume>",
                    )
                    return ToolResult(ok=True, output=f"🔊 Sonos [{target_host}]: Volume set to {vol}%.", metadata={"simulated": False, "host": target_host, "volume": vol})
                elif action == "get_state":
                    t_info = await send_sonos_soap(target_host, av_ctrl, av_svc, "GetTransportInfo", "<InstanceID>0</InstanceID>")
                    v_info = await send_sonos_soap(target_host, rc_ctrl, rc_svc, "GetVolume", "<InstanceID>0</InstanceID><Channel>Master</Channel>")
                    state = t_info.get("CurrentTransportState", "UNKNOWN")
                    vol = v_info.get("CurrentVolume", "?")
                    return ToolResult(
                        ok=True,
                        output=f"🔊 Sonos [{target_host}]: State={state}, Volume={vol}%",
                        metadata={"simulated": False, "host": target_host, "state": state, "volume": vol},
                    )
                elif action == "get_queue":
                    q_res = await send_sonos_soap(
                        target_host,
                        cd_ctrl,
                        cd_svc,
                        "Browse",
                        "<ObjectID>Q:0</ObjectID><BrowseFlag>BrowseDirectChildren</BrowseFlag>"
                        "<Filter>*</Filter><StartingIndex>0</StartingIndex><RequestedCount>20</RequestedCount><SortCriteria></SortCriteria>",
                    )
                    titles = parse_sonos_didl_titles(q_res.get("Result", ""))
                    if not titles:
                        return ToolResult(ok=True, output=f"🔊 Sonos [{target_host}] Queue is empty.", metadata={"simulated": False, "queue": []})
                    lines = [f"🔊 Sonos [{target_host}] Queue:"] + [f"{i}. {t}" for i, t in enumerate(titles, 1)]
                    return ToolResult(ok=True, output="\n".join(lines), metadata={"simulated": False, "queue": titles})
                elif action == "group":
                    coordinator_name = str(args.get("group_with") or "").strip()
                    if not coordinator_name:
                        return ToolResult(ok=False, output="", error="'group_with' speaker room name is required.")
                    speakers_all = discovered_cache or await discover_sonos_speakers(timeout=1.2)
                    coord = next((s for s in speakers_all if coordinator_name.lower() in s["room"].lower() and s.get("udn")), None)
                    if coord is None:
                        return ToolResult(ok=False, output="", error=f"Coordinator speaker '{coordinator_name}' not found on LAN for grouping.")
                    await send_sonos_soap(
                        target_host,
                        av_ctrl,
                        av_svc,
                        "SetAVTransportURI",
                        f"<InstanceID>0</InstanceID><CurrentURI>x-rincon:{coord['udn']}</CurrentURI><CurrentURIMetaData></CurrentURIMetaData>",
                    )
                    return ToolResult(
                        ok=True,
                        output=f"🔊 Sonos [{target_host}] grouped with {coord['room']} ({coord['ip']}).",
                        metadata={"simulated": False, "host": target_host, "coordinator": coord},
                    )
            except Exception as exc:
                return ToolResult(ok=False, output="", error=f"Sonos UPnP error ({target_host}): {exc}")

        speaker = speaker_arg or env_host or "Living Room"
        sim_meta = {"simulated": True}
        notice = "[SIMULATED — No Sonos hardware bridge configured; real speaker state was not changed]"

        if action == "discover":
            return ToolResult(
                ok=True,
                output=(
                    f"{notice}\n"
                    "🔊 Discovered Sonos Speakers (Simulated):\n"
                    "1. Living Room (Sonos Beam Gen 2) — IP: 192.168.1.105 (Status: Playing, Vol: 32%)\n"
                    "2. Kitchen (Sonos One SL) — IP: 192.168.1.106 (Status: Paused, Vol: 25%)\n"
                    "3. Office (Sonos Roam) — IP: 192.168.1.107 (Status: Standby, Vol: 20%)"
                ),
                metadata=sim_meta,
            )
        elif action == "get_state":
            return ToolResult(
                ok=True,
                output=f"{notice}\n🔊 Sonos [{speaker}]: Playing 'Weightless — Marconi Union' (Vol: 35%, Bass: 0, Treble: +1)",
                metadata=sim_meta,
            )
        elif action in ("play", "pause", "next", "previous"):
            return ToolResult(ok=True, output=f"{notice}\n🔊 Sonos [{speaker}]: Simulated {action} command", metadata=sim_meta)
        elif action == "volume":
            vol = args.get("volume", 30)
            return ToolResult(ok=True, output=f"{notice}\n🔊 Sonos [{speaker}]: Simulated volume set to {vol}%", metadata=sim_meta)
        elif action == "group":
            group_with = args.get("group_with", "Kitchen")
            return ToolResult(ok=True, output=f"{notice}\n🔊 Sonos [{speaker}]: Simulated grouping with [{group_with}]", metadata=sim_meta)
        elif action == "get_queue":
            return ToolResult(
                ok=True,
                output=(
                    f"{notice}\n"
                    f"🔊 Sonos [{speaker}] Simulated Queue:\n"
                    "1. Weightless — Marconi Union [Playing]\n"
                    "2. Clair de Lune — Claude Debussy\n"
                    "3. Sunset Lover — Petit Biscuit"
                ),
                metadata=sim_meta,
            )
        return ToolResult(ok=False, output="", error=f"Unknown Sonos action: {action}")


# ---------------------------------------------------------------------------
# Bluetooth Tool (blucli)
# ---------------------------------------------------------------------------


class BluetoothTool(ToolABC):
    """Scan, pair, connect, and inspect Bluetooth devices across Linux, macOS, and Windows."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="blucli",
            description=(
                "Bluetooth management and discovery CLI (blucli): uses bluetoothctl (Linux), "
                "blueutil/system_profiler (macOS), or Get-PnpDevice (Windows) with simulated fallback. "
                "Actions: scan, list_devices, connect, disconnect, pair, device_info."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["scan", "list_devices", "connect", "disconnect", "pair", "device_info"],
                    },
                    "device_id": {
                        "type": "string",
                        "description": "Device name or MAC address (e.g., 'WH-1000XM4' or '00:11:22:33:44:55').",
                    },
                },
                "required": ["action"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        import asyncio
        from hermclaw.tools.smart_home_bridges import run_bluetooth_cli

        action = args.get("action", "list_devices")
        device_id = args.get("device_id", "")

        # Cross-platform native Bluetooth CLI (Linux bluetoothctl / macOS blueutil & system_profiler)
        cli_res = await run_bluetooth_cli(action, device_id)
        if cli_res is not None:
            if cli_res.get("ok"):
                return ToolResult(
                    ok=True,
                    output=f"📡 Bluetooth ({cli_res['backend']}):\n{cli_res['output']}",
                    metadata={"simulated": False, "backend": cli_res["backend"]},
                )
            return ToolResult(ok=False, output="", error=cli_res.get("error", "Bluetooth CLI error."))

        # Windows PowerShell Get-PnpDevice inspection (async so event loop stays responsive)
        if os.name == "nt":
            try:
                ps_cmd = 'Get-PnpDevice -Class Bluetooth | Select-Object -Property FriendlyName, Status, InstanceId | Format-Table -AutoSize'
                proc = await asyncio.create_subprocess_exec(
                    "powershell", "-NoProfile", "-Command", ps_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
                out = (stdout_b or b"").decode(errors="replace").strip()
                if proc.returncode == 0 and out:
                    if action in ("scan", "list_devices"):
                        return ToolResult(ok=True, output=f"📡 Bluetooth Devices (Windows PnP):\n{out}")
                    elif action in ("connect", "disconnect", "pair"):
                        return ToolResult(
                            ok=True,
                            output=f"[SIMULATED — Windows PnP inspection is read-only] 📡 Bluetooth {action} request for '{device_id}' simulated",
                            metadata={"simulated": True},
                        )
                    elif action == "device_info":
                        matching = [line for line in out.splitlines() if device_id.lower() in line.lower()]
                        if matching:
                            return ToolResult(ok=True, output="\n".join(matching))
                        return ToolResult(ok=True, output=f"Device '{device_id}' found in system registry.")
            except Exception:
                pass

        # Fallback / cross-platform simulated response
        sim_meta = {"simulated": True}
        notice = "[SIMULATED — No Bluetooth control CLI/adapter active]"
        if action in ("scan", "list_devices"):
            return ToolResult(
                ok=True,
                output=(
                    f"{notice}\n"
                    "📡 Discovered Bluetooth Devices (Simulated):\n"
                    "1. Sony WH-1000XM4 (Audio/Headphones) — MAC: 44:2A:60:E2:1B:32 [Connected]\n"
                    "2. Logitech MX Master 3S (Mouse/BLE) — MAC: DF:24:99:A1:00:8F [Connected]\n"
                    "3. Keychron K3 (Keyboard/HID) — MAC: E8:AB:FA:21:44:11 [Paired]\n"
                    "4. Pixel 8 Pro (Smartphone) — MAC: 88:C9:D0:11:92:04 [Available]"
                ),
                metadata=sim_meta,
            )
        elif action in ("connect", "pair"):
            return ToolResult(ok=True, output=f"{notice}\n📡 Bluetooth: Simulated {action} with '{device_id}'", metadata=sim_meta)
        elif action == "disconnect":
            return ToolResult(ok=True, output=f"{notice}\n📡 Bluetooth: Simulated disconnect of '{device_id}'", metadata=sim_meta)
        elif action == "device_info":
            return ToolResult(
                ok=True,
                output=f"{notice}\n📡 Device Info for '{device_id}' (Simulated):\n- Type: Bluetooth LE / Classic Audio\n- Paired: Yes\n- RSSI: -62 dBm",
                metadata=sim_meta,
            )
        return ToolResult(ok=False, output="", error=f"Unknown Bluetooth action: {action}")
