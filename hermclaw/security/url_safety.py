"""URL safety validation.

Validates URLs before the agent fetches them, protecting against:
- SSRF via private/internal IPs (127.0.0.1, 10.x, 192.168.x, etc.)
- Dangerous protocols (file://, ftp://, etc.)
- Known-malicious domains (extensible blocklist)
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlparse

import structlog

logger = structlog.get_logger(__name__)

_ALLOWED_SCHEMES = {"http", "https"}

# Domains the agent should never fetch (extensible)
_BLOCKED_DOMAINS: set[str] = set()

# Patterns for metadata endpoints (cloud SSRF targets)
_METADATA_PATHS = re.compile(
    r"/(latest/meta-data|computeMetadata|metadata\.google|instance|opc/v[12])", re.IGNORECASE
)


class UnsafeURLError(Exception):
    """Raised when a URL fails safety validation."""
    pass


_NAT64_NETWORK = ipaddress.IPv6Network("64:ff9b::/96")


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if *ip* is private, loopback, link-local, or reserved (unwrapping IPv4-mapped / NAT64)."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_disallowed_ip(ip.ipv4_mapped)
        if ip in _NAT64_NETWORK:
            embedded_v4 = ipaddress.IPv4Address(ip.packed[-4:])
            return _is_disallowed_ip(embedded_v4)
    return ip.is_private or ip.is_reserved or ip.is_loopback or ip.is_link_local


def _is_private_ip(hostname: str) -> bool:
    """Check if a hostname resolves to a private/reserved IP."""
    try:
        ip = ipaddress.ip_address(hostname)
        return _is_disallowed_ip(ip)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        for _, _, _, _, addr in infos:
            # Strip IPv6 zone index if present (e.g. 'fe80::1%eth0')
            ip_str = str(addr[0]).split("%", 1)[0]
            ip = ipaddress.ip_address(ip_str)
            if _is_disallowed_ip(ip):
                return True
    except (socket.gaierror, OSError, ValueError):
        pass
    return False


def validate_url(url: str, *, allow_private: bool = False) -> str:
    """Validate a URL for safety. Returns the normalized URL on success.
    Raises UnsafeURLError if the URL is potentially dangerous."""
    parsed = urlparse(url)

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise UnsafeURLError(
            f"Blocked URL scheme '{parsed.scheme}'. Only HTTP/HTTPS allowed."
        )

    hostname = parsed.hostname
    if not hostname:
        raise UnsafeURLError("URL has no hostname.")

    if hostname.lower() in _BLOCKED_DOMAINS:
        raise UnsafeURLError(f"Domain '{hostname}' is on the blocklist.")

    if not allow_private and _is_private_ip(hostname):
        # Exception for localhost Ollama
        if hostname in ("localhost", "127.0.0.1") and parsed.port == 11434:
            pass
        else:
            raise UnsafeURLError(
                f"URL resolves to a private/internal IP (SSRF risk). Host: {hostname}"
            )

    if _METADATA_PATHS.search(parsed.path):
        raise UnsafeURLError("URL targets a cloud metadata endpoint (SSRF risk).")

    logger.debug("url_safety.validated", url=url)
    return url


def is_loopback_http_url(url: str) -> bool:
    """Return True strictly for genuine http/https loopback hosts (never prefix-spoofed domains)."""
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def is_safe_url(url: str, *, allow_private: bool = False) -> bool:
    """Non-throwing variant: returns True if URL passes validation."""
    try:
        validate_url(url, allow_private=allow_private)
        return True
    except UnsafeURLError:
        return False


def add_blocked_domain(domain: str) -> None:
    """Add a domain to the blocklist at runtime."""
    _BLOCKED_DOMAINS.add(domain.lower())
    logger.info("url_safety.domain_blocked", domain=domain)
