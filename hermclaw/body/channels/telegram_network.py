"""Telegram Bot API network transport & identifier helpers (adapted from hermes-agent).

Provides:
- Proxy URL resolution honoring TELEGRAM_PROXY / HTTPS_PROXY / HTTP_PROXY / ALL_PROXY + NO_PROXY
- CLOSE_WAIT-safe ``httpx.Limits`` keepalive bounds
- ``TelegramFallbackTransport`` that preserves logical host + TLS SNI (``api.telegram.org``)
  while automatically failing over to DoH-discovered or seed Telegram IPv4 endpoints
- ``normalize_telegram_chat_id`` supporting both numeric IDs and ``@username`` strings
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
from typing import Any, Iterable, Optional, Union
from urllib.parse import urlparse

import httpx
import structlog

logger = structlog.get_logger(__name__)

_TELEGRAM_API_HOST = "api.telegram.org"
_DOH_TIMEOUT = 4.0
_TELEGRAM_USERNAME_RE = re.compile(r"@[A-Za-z0-9_]{4,32}")

_DOH_PROVIDERS: list[dict[str, Any]] = [
    {
        "url": "https://dns.google/resolve",
        "params": {"name": _TELEGRAM_API_HOST, "type": "A"},
        "headers": {},
    },
    {
        "url": "https://cloudflare-dns.com/dns-query",
        "params": {"name": _TELEGRAM_API_HOST, "type": "A"},
        "headers": {"Accept": "application/dns-json"},
    },
]

# Stable Telegram Bot API endpoints in 149.154.160.0/20
_SEED_FALLBACK_IPS: list[str] = ["149.154.166.110", "149.154.167.220"]


def normalize_telegram_chat_id(chat_id: Any) -> Union[int, str]:
    """Return int for numeric chat IDs (including negative channel IDs) or stripped string for @usernames."""
    chat_id_str = str(chat_id).strip()
    try:
        return int(chat_id_str)
    except (TypeError, ValueError):
        return chat_id_str


def platform_httpx_limits(
    *,
    max_connections: int = 100,
    max_keepalive_connections: int = 10,
    keepalive_expiry: float = 2.0,
) -> httpx.Limits:
    """Tight keepalive pool limits so proxy/Windows CLOSE_WAIT sockets drain aggressively."""
    raw_exp = os.environ.get("HERMCLAW_GATEWAY_HTTPX_KEEPALIVE_EXPIRY", "").strip()
    if raw_exp:
        try:
            v = float(raw_exp)
            if v > 0:
                keepalive_expiry = v
        except ValueError:
            pass
    return httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive_connections,
        keepalive_expiry=keepalive_expiry,
    )


def _normalize_proxy_url(raw: str) -> Optional[str]:
    clean = str(raw or "").strip()
    if not clean:
        return None
    if "://" not in clean:
        clean = f"http://{clean}"
    return clean


def _should_bypass_proxy(target_hosts: Iterable[str]) -> bool:
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    entries = [e.strip().lower() for e in no_proxy.split(",") if e.strip()]
    if not entries:
        return False
    if "*" in entries:
        return True
    for raw_host in target_hosts:
        h = str(raw_host or "").split(":", 1)[0].strip().lower()
        if not h:
            continue
        for entry in entries:
            e_host = entry.split(":", 1)[0]
            if h == e_host or (e_host.startswith(".") and h.endswith(e_host)) or h.endswith(f".{e_host}"):
                return True
    return False


def resolve_telegram_proxy_url(target_hosts: Optional[Iterable[str]] = None) -> Optional[str]:
    """Return configured proxy URL from TELEGRAM_PROXY or HTTPS_PROXY/HTTP_PROXY/ALL_PROXY unless NO_PROXY matches."""
    hosts = list(target_hosts) if target_hosts is not None else [_TELEGRAM_API_HOST]
    for env_key in (
        "TELEGRAM_PROXY",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "all_proxy",
    ):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            if _should_bypass_proxy(hosts):
                return None
            return _normalize_proxy_url(raw)
    return None


def _normalize_fallback_ips(values: Iterable[str]) -> list[str]:
    normalized: list[str] = []
    for value in values:
        raw = str(value).strip()
        if not raw:
            continue
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if addr.version != 4:
            continue
        if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            continue
        normalized.append(str(addr))
    return normalized


def parse_fallback_ip_env(value: Optional[str]) -> list[str]:
    if not value:
        return []
    return _normalize_fallback_ips(part.strip() for part in value.split(","))


def _resolve_system_dns() -> set[str]:
    try:
        results = socket.getaddrinfo(_TELEGRAM_API_HOST, 443, socket.AF_INET)
        return {addr[4][0] for addr in results}
    except Exception:
        return set()


async def _query_doh_provider(client: httpx.AsyncClient, provider: dict[str, Any]) -> list[str]:
    try:
        resp = await client.get(provider["url"], params=provider["params"], headers=provider["headers"])
        resp.raise_for_status()
        data = resp.json()
        ips: list[str] = []
        for answer in data.get("Answer", []):
            if answer.get("type") != 1:
                continue
            raw = str(answer.get("data", "")).strip()
            try:
                ipaddress.ip_address(raw)
                ips.append(raw)
            except ValueError:
                continue
        return ips
    except Exception:
        return []


async def discover_fallback_ips() -> list[str]:
    """Discover Telegram Bot API IPv4 addresses via Google/Cloudflare DoH + seed fallback IPs."""
    env_ips = parse_fallback_ip_env(os.environ.get("HERMCLAW_TELEGRAM_FALLBACK_IPS"))
    if env_ips:
        return env_ips

    proxy_url = resolve_telegram_proxy_url(["dns.google", "cloudflare-dns.com"])
    client_kw: dict[str, Any] = {"timeout": httpx.Timeout(_DOH_TIMEOUT)}
    if proxy_url:
        client_kw["proxy"] = proxy_url

    doh_ips: list[str] = []
    try:
        async with httpx.AsyncClient(**client_kw) as client:
            doh_tasks = [_query_doh_provider(client, p) for p in _DOH_PROVIDERS]
            sys_task = asyncio.to_thread(_resolve_system_dns)
            results = await asyncio.gather(sys_task, *doh_tasks, return_exceptions=True)
        for r in results[1:]:
            if isinstance(r, list):
                doh_ips.extend(r)
    except Exception:
        pass

    seen: set[str] = set()
    deduped: list[str] = []
    for ip in doh_ips:
        if ip not in seen:
            seen.add(ip)
            deduped.append(ip)
    validated = _normalize_fallback_ips(deduped)
    if validated:
        return validated
    return list(_SEED_FALLBACK_IPS)


def _rewrite_request_for_ip(request: httpx.Request, ip: str) -> httpx.Request:
    original_host = request.url.host or _TELEGRAM_API_HOST
    url = request.url.copy_with(host=ip)
    headers = request.headers.copy()
    headers["host"] = original_host
    extensions = dict(request.extensions)
    extensions["sni_hostname"] = original_host
    return httpx.Request(
        method=request.method,
        url=url,
        headers=headers,
        stream=request.stream,
        extensions=extensions,
    )


def _is_retryable_connect_error(exc: Exception) -> bool:
    return isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError))


class TelegramFallbackTransport(httpx.AsyncBaseTransport):
    """Retry Telegram Bot API requests via discovered/seed fallback IPs while preserving TLS SNI."""

    def __init__(self, fallback_ips: Iterable[str], **transport_kwargs: Any) -> None:
        self._fallback_ips = list(dict.fromkeys(_normalize_fallback_ips(fallback_ips)))
        proxy_url = resolve_telegram_proxy_url([_TELEGRAM_API_HOST, *self._fallback_ips])
        if proxy_url and "proxy" not in transport_kwargs:
            transport_kwargs["proxy"] = proxy_url
        self._primary = httpx.AsyncHTTPTransport(**transport_kwargs)
        self._fallbacks = {
            ip: httpx.AsyncHTTPTransport(**transport_kwargs) for ip in self._fallback_ips
        }
        self._sticky_ip: Optional[str] = None
        self._sticky_lock = asyncio.Lock()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != _TELEGRAM_API_HOST or not self._fallback_ips:
            return await self._primary.handle_async_request(request)

        sticky_ip = self._sticky_ip
        attempt_order: list[Optional[str]] = [sticky_ip] if sticky_ip else [None]
        if sticky_ip:
            attempt_order.append(None)
        for ip in self._fallback_ips:
            if ip != sticky_ip:
                attempt_order.append(ip)

        last_error: Optional[Exception] = None
        for ip in attempt_order:
            candidate = request if ip is None else _rewrite_request_for_ip(request, ip)
            transport = self._primary if ip is None else self._fallbacks[ip]
            try:
                response = await transport.handle_async_request(candidate)
                if ip is not None and self._sticky_ip != ip:
                    async with self._sticky_lock:
                        if self._sticky_ip != ip:
                            self._sticky_ip = ip
                            logger.warning("telegram.using_sticky_fallback_ip", ip=ip)
                return response
            except Exception as exc:
                last_error = exc
                if not _is_retryable_connect_error(exc):
                    raise
                if ip is not None and ip == self._sticky_ip:
                    async with self._sticky_lock:
                        if self._sticky_ip == ip:
                            self._sticky_ip = None
                continue

        if last_error is None:
            raise RuntimeError("All Telegram fallback endpoints failed without recording an error.")
        raise last_error

    async def aclose(self) -> None:
        await self._primary.aclose()
        for transport in self._fallbacks.values():
            await transport.aclose()


async def build_telegram_httpx_async_client(
    *,
    timeout: float = 25.0,
    connect_timeout: float = 15.0,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient tuned for Telegram Bot API (proxy + fallback IPs + keepalive bounds)."""
    t_val = max(15.0, float(timeout))
    timeout_cfg = httpx.Timeout(t_val, connect=float(connect_timeout))
    limits = platform_httpx_limits()
    proxy_url = resolve_telegram_proxy_url()
    disable_fallback = os.environ.get("HERMCLAW_TELEGRAM_DISABLE_FALLBACK_IPS", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    if proxy_url:
        return httpx.AsyncClient(timeout=timeout_cfg, proxy=proxy_url, limits=limits)
    if not disable_fallback:
        ips = await discover_fallback_ips()
        if ips:
            return httpx.AsyncClient(
                timeout=timeout_cfg,
                transport=TelegramFallbackTransport(ips, limits=limits),
            )
    return httpx.AsyncClient(timeout=timeout_cfg, limits=limits)


def chunk_telegram_message(text: str, max_len: int = 4096) -> list[str]:
    """Split long replies cleanly within Telegram's 4096-character limit."""
    raw = str(text or "")
    if len(raw) <= max_len:
        return [raw]
    chunks: list[str] = []
    remaining = raw
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at < max_len // 2:
            split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks or [raw[:max_len]]
