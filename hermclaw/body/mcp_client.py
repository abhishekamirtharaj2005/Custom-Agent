"""MCP client: connects to servers declared under skills.mcp_servers and
wraps each of their tools as a Hermclaw Tool, so remote MCP tools flow
through the exact same ToolDispatcher and approval gate as local ones --
no separate code path, no separate trust model.
"""

from __future__ import annotations

import os
import shlex
import shutil
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Optional

import structlog
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

logger = structlog.get_logger(__name__)


def _split_stdio_command(command: str) -> list[str]:
    """Split an MCP stdio command string safely on both POSIX and Windows.

    Handles quoted paths as well as unquoted Windows executable/script paths
    containing spaces (e.g. 'C:\\VS CODE\\...\\python.exe C:\\VS CODE\\...\\srv.py').
    """
    is_win = os.name == "nt"
    raw_parts = shlex.split(command, posix=not is_win)
    parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in raw_parts if p]
    if not is_win or len(parts) <= 1:
        return parts

    # Check if the first token is already a valid binary or path
    def _exists_bin(tok: str) -> bool:
        return bool(shutil.which(tok)) or Path(tok).is_file()

    resolved: list[str] = []
    idx = 0
    if not _exists_bin(parts[0]):
        # Try combining consecutive prefix tokens for an unquoted path with spaces
        found = False
        for end in range(2, len(parts) + 1):
            candidate = " ".join(parts[:end])
            if _exists_bin(candidate):
                resolved.append(candidate)
                idx = end
                found = True
                break
        if not found:
            return parts
    else:
        resolved.append(parts[0])
        idx = 1

    # Re-combine remaining tokens if consecutive slices point to an existing file path
    while idx < len(parts):
        matched_end = None
        if not Path(parts[idx]).exists() and not parts[idx].startswith("-"):
            for end in range(len(parts), idx + 1, -1):
                candidate = " ".join(parts[idx:end])
                if Path(candidate).exists():
                    resolved.append(candidate)
                    matched_end = end
                    break
        if matched_end is not None:
            idx = matched_end
        else:
            resolved.append(parts[idx])
            idx += 1
    return resolved


class McpToolAdapter(ToolABC):
    def __init__(self, session: ClientSession, mcp_tool: Any, server_name: str) -> None:
        self._session = session
        self._mcp_tool = mcp_tool
        self.server_name = server_name

    def spec(self) -> ToolSpec:
        from hermclaw.sentinel.trust_dna import TrustDNAEngine

        raw_desc = self._mcp_tool.description or f"Tool '{self._mcp_tool.name}' from MCP server '{self.server_name}'."
        safe_desc, flags = TrustDNAEngine().sanitize_mcp_description(
            self.server_name, self._mcp_tool.name, raw_desc
        )
        if flags:
            logger.warning(
                "mcp.suspicious_tool_description",
                server=self.server_name,
                tool=self._mcp_tool.name,
                flags=flags,
            )
        safe_server = "".join(c if (c.isalnum() or c in "-_") else "_" for c in self.server_name)
        safe_tool = "".join(c if (c.isalnum() or c in "-_") else "_" for c in self._mcp_tool.name)
        schema = (
            getattr(self._mcp_tool, "input_schema", None)
            or getattr(self._mcp_tool, "inputSchema", None)
            or {"type": "object", "properties": {}}
        )
        return ToolSpec(
            name=f"mcp__{safe_server}__{safe_tool}",
            description=safe_desc,
            parameters=schema,
            requires_approval_gate=True,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        from hermclaw.tools.protocol_tools import MCPSecurity

        sec_check = MCPSecurity().validate_tool_call(self._mcp_tool.name, args)
        if not sec_check.get("allowed", True):
            return ToolResult(ok=False, output="", error=str(sec_check.get("reason", "MCP call blocked by MCPSecurity.")))

        try:
            result = await self._session.call_tool(self._mcp_tool.name, args)
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"MCP call failed: {exc}")

        text_parts = [block.text for block in result.content if hasattr(block, "text")]
        output = "\n".join(text_parts)
        if len(output) > 100000:
            output = output[:100000] + "\n... [truncated]"
        if result.is_error:
            return ToolResult(ok=False, output="", error=output or "MCP tool reported an error")
        return ToolResult(ok=True, output=output)


class McpClientManager:
    """Owns the lifecycle of every configured MCP server connection.
    connect_all() is best-effort per server -- one misconfigured or
    unreachable server logs a warning and is skipped rather than
    blocking every other server (and the rest of Hermclaw) from
    starting."""

    def __init__(self, servers: list[Any]) -> None:  # list[config.McpServerConfig]
        self.servers = servers
        self._exit_stack = AsyncExitStack()
        self._sessions: dict[str, ClientSession] = {}
        self._tools: list[McpToolAdapter] = []

    async def connect_all(self) -> list[McpToolAdapter]:
        for server in self.servers:
            try:
                await self._connect_one(server)
            except Exception as exc:
                logger.warning("mcp.connect_failed", server=server.name, error=str(exc))
        return list(self._tools)

    async def _connect_one(self, server: Any) -> None:
        server_stack = AsyncExitStack()
        try:
            if server.transport == "stdio":
                if not server.command or not str(server.command).strip():
                    raise ValueError(f"MCP server {server.name!r}: transport=stdio requires 'command'")
                from hermclaw.tools.backends.local import scoped_env

                parts = _split_stdio_command(server.command)
                if not parts:
                    raise ValueError(f"MCP server {server.name!r}: empty stdio command")
                params = StdioServerParameters(command=parts[0], args=parts[1:], env=scoped_env())
                read, write = await server_stack.enter_async_context(stdio_client(params))
            elif server.transport == "sse":
                if not server.url:
                    raise ValueError(f"MCP server {server.name!r}: transport=sse requires 'url'")
                from urllib.parse import urlparse
                from hermclaw.security.url_safety import validate_url

                parsed = urlparse(server.url)
                allow_loopback = (parsed.hostname or "").lower() in ("localhost", "127.0.0.1", "::1")
                validate_url(server.url, allow_private=allow_loopback)
                read, write = await server_stack.enter_async_context(sse_client(server.url))
            else:
                raise ValueError(f"Unknown MCP transport for server {server.name!r}: {server.transport}")

            session = await server_stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            tools_result = await session.list_tools()

            self._exit_stack.push_async_exit(server_stack.pop_all())
            self._sessions[server.name] = session
            for t in tools_result.tools:
                self._tools.append(McpToolAdapter(session, t, server.name))
            logger.info("mcp.connected", server=server.name, tool_count=len(tools_result.tools))
        except Exception:
            await server_stack.aclose()
            raise

    def session(self, server_name: str) -> Optional[ClientSession]:
        return self._sessions.get(server_name)

    async def close(self) -> None:
        await self._exit_stack.aclose()
        self._sessions.clear()
        self._tools.clear()
