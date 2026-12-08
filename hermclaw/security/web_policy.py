"""Websearch safety policy engine (`off` | `on` | `safe` | `selected`).

Centralizes URL/domain normalization, wildcard matching, curated safe-site
lists, search query scoping, result filtering, and runtime enforcement across
all search, scrape, fetch, and browser navigation tools.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import re
from typing import Any, Iterable, Literal, Optional
from urllib.parse import urlparse

import structlog

from hermclaw.security.url_safety import UnsafeURLError, validate_url

logger = structlog.get_logger(__name__)

WebSearchMode = Literal["off", "on", "safe", "selected"]
WEBSEARCH_MODES: tuple[str, ...] = ("off", "on", "safe", "selected")

WEBSEARCH_MODE_INFO: dict[str, dict[str, str]] = {
    "off": {
        "label": "Websearch Off",
        "short": "Off",
        "description": "Agent will not perform web searches or browse external websites.",
    },
    "on": {
        "label": "Websearch On",
        "short": "All Web",
        "description": "Agent can search and read any public website (SSRF & private-IP guard active).",
    },
    "safe": {
        "label": "Safe Websearch",
        "short": "Safe Sites",
        "description": "Restricts searches and external fetches to the curated fixed list of trusted websites plus strict SafeSearch.",
    },
    "selected": {
        "label": "Selected Websearch",
        "short": "Selected Sites",
        "description": "Strict allowlist: agent can only search and access websites you explicitly add.",
    },
}

# Fixed curated safe websites grouped transparently by category.
SAFE_WEBSEARCH_CATEGORIES: dict[str, list[str]] = {
    "Encyclopedias & Knowledge": [
        "wikipedia.org",
        "wikimedia.org",
        "wikidata.org",
        "britannica.com",
    ],
    "Official Docs & Standards": [
        "docs.python.org",
        "pypi.org",
        "developer.mozilla.org",
        "w3.org",
        "learn.microsoft.com",
        "github.com",
        "docs.github.com",
        "nodejs.org",
        "typescriptlang.org",
        "doc.rust-lang.org",
        "go.dev",
        "kubernetes.io",
        "react.dev",
        "fastapi.tiangolo.com",
        "docs.pydantic.dev",
        "docker.com",
    ],
    "Engineering Q&A": [
        "stackoverflow.com",
        "stackexchange.com",
        "superuser.com",
        "serverfault.com",
    ],
    "Research & Science": [
        "arxiv.org",
        "ncbi.nlm.nih.gov",
        "pubmed.ncbi.nlm.nih.gov",
        "nature.com",
        "science.org",
        "ieee.org",
        "acm.org",
        "scholar.google.com",
    ],
    "Public Agencies & Reference News": [
        "who.int",
        "cdc.gov",
        "nih.gov",
        "nasa.gov",
        "nist.gov",
        "data.gov",
        "reuters.com",
        "apnews.com",
        "bbc.com",
        "bbc.co.uk",
    ],
}

SAFE_WEBSEARCH_DOMAINS: tuple[str, ...] = tuple(
    domain
    for domains in SAFE_WEBSEARCH_CATEGORIES.values()
    for domain in domains
)

# Representative search-query scoping groups for `safe` mode so web search
# backends return high-signal results from trusted sites instead of wasting
# result slots on untrusted pages that get filtered out.
SAFE_SEARCH_CORE_SCOPE: tuple[str, ...] = (
    "wikipedia.org",
    "docs.python.org",
    "developer.mozilla.org",
    "github.com",
    "stackoverflow.com",
    "arxiv.org",
    "learn.microsoft.com",
    "nih.gov",
)

SELECTED_WEBSITE_PRESETS: list[dict[str, str]] = [
    {"domain": "wikipedia.org", "label": "Wikipedia"},
    {"domain": "docs.python.org", "label": "Python Docs"},
    {"domain": "developer.mozilla.org", "label": "MDN Web Docs"},
    {"domain": "github.com", "label": "GitHub"},
    {"domain": "stackoverflow.com", "label": "Stack Overflow"},
    {"domain": "arxiv.org", "label": "arXiv"},
    {"domain": "pubmed.ncbi.nlm.nih.gov", "label": "PubMed"},
    {"domain": "learn.microsoft.com", "label": "Microsoft Learn"},
    {"domain": "pypi.org", "label": "PyPI"},
    {"domain": "bbc.com", "label": "BBC News"},
    {"domain": "*.gov", "label": "All .gov sites"},
    {"domain": "*.edu", "label": "All .edu sites"},
]

SEARCH_TOOL_NAMES: frozenset[str] = frozenset({"web_search", "exa_search", "tavily_search"})
FETCH_TOOL_NAMES: frozenset[str] = frozenset(
    {"url_read", "web_readability", "firecrawl_scrape", "browser", "browser_vision"}
)

_DOMAIN_RE = re.compile(
    r"^(?:\*\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z]{2,63}|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})$"
)
_SITE_OP_RE = re.compile(r"(?:^|\s|\()site:([^\s\)]+)", re.IGNORECASE)
_LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclasses.dataclass
class PolicyDecision:
    """Result of evaluating a search query or URL against WebSearchPolicy."""

    allowed: bool
    mode: str
    reason: str = ""
    host: str = ""
    matched_rule: str = ""


def _is_private_or_loopback_literal(host: str) -> bool:
    if host in _LOCAL_HOSTS or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local
    except ValueError:
        return False


def extract_hostname(url_or_domain: str) -> str:
    """Extract normalized lowercase hostname from a URL or bare host string."""
    raw = (url_or_domain or "").strip()
    if not raw:
        return ""
    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    return host


def normalize_domain_entry(raw_entry: str) -> str:
    """Validate and normalize a domain/URL allowlist or blocklist entry.

    Accepts bare domains (`docs.python.org`), wildcard suffix rules (`*.gov`,
    `*.edu`, `*.wikipedia.org`), or full HTTP(S) URLs (`https://github.com/org`).
    """
    raw = (raw_entry or "").strip()
    if not raw:
        raise ValueError("Website entry cannot be empty.")

    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"Unsupported URL scheme in '{raw}'. Use http(s) or a domain name.")
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    else:
        # Strip optional path/query/port from bare host input like github.com/foo
        host_part = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if ":" in host_part and not host_part.startswith("["):
            host_part = host_part.rsplit(":", 1)[0]
        host = host_part.strip().lower().rstrip(".")

    if host.startswith("www.") and len(host) > 4:
        host = host[4:]

    if not host or host in {"*", "*.*"}:
        raise ValueError(f"Invalid website domain pattern: '{raw_entry}'.")

    check_host = host[2:] if host.startswith("*.") else host
    if _is_private_or_loopback_literal(check_host):
        raise ValueError(f"Private or loopback addresses cannot be added: '{raw_entry}'.")

    if not _DOMAIN_RE.match(host):
        raise ValueError(
            f"Invalid website domain '{raw_entry}'. Enter a domain like 'wikipedia.org' or '*.edu'."
        )
    return host


def normalize_domain_list(entries: Iterable[str] | str | None) -> list[str]:
    """Parse, validate, and deduplicate a list or delimited text of websites."""
    if entries is None:
        return []
    if isinstance(entries, str):
        tokens = [t.strip() for t in re.split(r"[\s,;]+", entries) if t.strip()]
    else:
        tokens = []
        for item in entries:
            for sub in re.split(r"[\s,;]+", str(item or "")):
                if sub.strip():
                    tokens.append(sub.strip())

    seen: set[str] = set()
    normalized: list[str] = []
    for tok in tokens:
        norm = normalize_domain_entry(tok)
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized


def domain_matches_rule(hostname: str, rule: str) -> bool:
    """Return True if *hostname* matches domain rule *rule* (supports Apex, subdomains, and `*.suffix`)."""
    host = (hostname or "").strip().lower().rstrip(".")
    pat = (rule or "").strip().lower().rstrip(".")
    if not host or not pat:
        return False
    if pat.startswith("*."):
        suffix = pat[2:]
        return host == suffix or host.endswith("." + suffix)
    return host == pat or host.endswith("." + pat)


def _find_matching_rule(hostname: str, rules: Iterable[str]) -> str:
    for rule in rules:
        if domain_matches_rule(hostname, rule):
            return rule
    return ""


class WebSearchPolicy:
    """Live policy object enforced by ToolDispatcher, web tools, and agent loop."""

    def __init__(
        self,
        *,
        mode: str = "on",
        allowed_domains: Iterable[str] = (),
        blocked_domains: Iterable[str] = (),
        enforce_on_fetch: bool = True,
        network_enabled: bool = True,
    ) -> None:
        self.mode: str = "on"
        self.allowed_domains: list[str] = []
        self.blocked_domains: list[str] = []
        self.enforce_on_fetch: bool = True
        self.network_enabled: bool = True
        self.version: int = 0
        self.stats: dict[str, int] = {
            "searches_total": 0,
            "searches_blocked": 0,
            "urls_blocked": 0,
            "results_filtered": 0,
        }
        self.update(
            mode=mode,
            allowed_domains=list(allowed_domains),
            blocked_domains=list(blocked_domains),
            enforce_on_fetch=enforce_on_fetch,
            network_enabled=network_enabled,
        )

    @classmethod
    def from_config(cls, tools_cfg: Any) -> "WebSearchPolicy":
        ws = getattr(tools_cfg, "websearch", None)
        network_enabled = bool(getattr(tools_cfg, "network_enabled", True))
        if ws is None:
            return cls(mode="on", network_enabled=network_enabled)
        return cls(
            mode=ws.mode,
            allowed_domains=list(ws.allowed_domains),
            blocked_domains=list(ws.blocked_domains),
            enforce_on_fetch=bool(ws.enforce_on_fetch),
            network_enabled=network_enabled,
        )

    def update(
        self,
        *,
        mode: Optional[str] = None,
        allowed_domains: Optional[list[str] | str] = None,
        blocked_domains: Optional[list[str] | str] = None,
        enforce_on_fetch: Optional[bool] = None,
        network_enabled: Optional[bool] = None,
    ) -> None:
        if mode is not None:
            norm_mode = str(mode).strip().lower()
            if norm_mode not in WEBSEARCH_MODES:
                raise ValueError(
                    f"Invalid websearch mode '{mode}'. Must be one of: {', '.join(WEBSEARCH_MODES)}."
                )
            self.mode = norm_mode
        if allowed_domains is not None:
            self.allowed_domains = normalize_domain_list(allowed_domains)
        if blocked_domains is not None:
            self.blocked_domains = normalize_domain_list(blocked_domains)
        if enforce_on_fetch is not None:
            self.enforce_on_fetch = bool(enforce_on_fetch)
        if network_enabled is not None:
            self.network_enabled = bool(network_enabled)
        self.version += 1

    @property
    def is_search_disabled(self) -> bool:
        return (not self.network_enabled) or self.mode == "off"

    def active_allowlist(self) -> tuple[str, ...]:
        """Return active domain allowlist when mode restricts destinations, else empty."""
        if self.mode == "safe":
            return SAFE_WEBSEARCH_DOMAINS
        if self.mode == "selected":
            return tuple(self.allowed_domains)
        return ()

    def check_search(self, query: str, *, record_stats: bool = True) -> PolicyDecision:
        """Check whether a web search query is permitted to run under the active policy."""
        if record_stats:
            self.stats["searches_total"] += 1
        if not self.network_enabled:
            if record_stats:
                self.stats["searches_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                reason="Web search blocked because `tools.network_enabled` is disabled.",
            )
        if self.mode == "off":
            if record_stats:
                self.stats["searches_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                reason=(
                    "Websearch is disabled (Settings -> Websearch Mode: off). "
                    "Answer using local files, memory, or ask the user before enabling web search."
                ),
            )
        if self.mode == "selected" and not self.allowed_domains:
            if record_stats:
                self.stats["searches_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                reason=(
                    "Selected Websearch mode is active, but no allowed websites are configured yet. "
                    "Add at least one website domain in Settings -> Websearch Safety."
                ),
            )

        # Reject queries with explicit `site:<domain>` targeting forbidden domains.
        for raw_site in _SITE_OP_RE.findall(query or ""):
            site_host = extract_hostname(raw_site)
            if not site_host:
                continue
            blocked_rule = _find_matching_rule(site_host, self.blocked_domains)
            if blocked_rule:
                if record_stats:
                    self.stats["searches_blocked"] += 1
                return PolicyDecision(
                    allowed=False,
                    mode=self.mode,
                    host=site_host,
                    matched_rule=blocked_rule,
                    reason=f"Search target 'site:{site_host}' is blocked by rule '{blocked_rule}'.",
                )
            allowlist = self.active_allowlist()
            if allowlist and not _find_matching_rule(site_host, allowlist):
                if record_stats:
                    self.stats["searches_blocked"] += 1
                return PolicyDecision(
                    allowed=False,
                    mode=self.mode,
                    host=site_host,
                    reason=(
                        f"Search target 'site:{site_host}' is not allowed under "
                        f"websearch mode '{self.mode}'."
                    ),
                )

        return PolicyDecision(allowed=True, mode=self.mode)

    def scope_query(self, query: str) -> str:
        """Scope search engine query with `site:` constraints when useful."""
        q = (query or "").strip()
        if not q:
            return q
        # Respect already-validated explicit `site:` queries.
        if _SITE_OP_RE.search(q):
            return q

        if self.mode == "selected" and self.allowed_domains:
            terms = [f"site:{d.removeprefix('*.')}" for d in self.allowed_domains[:8]]
            scope = " OR ".join(terms)
            return f"{q} ({scope})" if len(terms) > 1 else f"{q} {scope}"
        return q

    def safe_fallback_scoped_queries(self, query: str) -> list[str]:
        """Return curated `site:` scoped queries for `safe` mode fallback."""
        q = (query or "").strip()
        if not q or _SITE_OP_RE.search(q):
            return [q]
        terms = " OR ".join(f"site:{d}" for d in SAFE_SEARCH_CORE_SCOPE)
        return [f"{q} ({terms})"]

    def include_domains_param(self) -> Optional[list[str]]:
        """Domain list suitable for Exa/Tavily native `include_domains` API parameters."""
        if self.mode == "selected":
            return [d.removeprefix("*.") for d in self.allowed_domains]
        if self.mode == "safe":
            return list(SAFE_WEBSEARCH_DOMAINS)
        return None

    def is_url_allowed(
        self,
        url: str,
        *,
        for_fetch: bool = False,
        allow_local_preview: bool = False,
        check_ssrf: bool = False,
        record_stats: bool = True,
    ) -> PolicyDecision:
        """Check whether *url* may be accessed or surfaced under the current policy."""
        raw_url = (url or "").strip()
        if not raw_url:
            return PolicyDecision(allowed=False, mode=self.mode, reason="URL is empty.")

        parsed = urlparse(raw_url)
        scheme = (parsed.scheme or "").lower()

        if allow_local_preview and scheme == "file":
            return PolicyDecision(allowed=True, mode=self.mode, host="local-file", matched_rule="local-preview")

        if scheme not in {"http", "https"}:
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                reason=f"Blocked URL scheme '{scheme}'. Only HTTP/HTTPS allowed.",
            )

        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if not host:
            return PolicyDecision(allowed=False, mode=self.mode, reason="URL has no hostname.")

        if allow_local_preview and host in _LOCAL_HOSTS:
            return PolicyDecision(allowed=True, mode=self.mode, host=host, matched_rule="localhost-preview")

        if check_ssrf:
            try:
                validate_url(raw_url, allow_private=False)
            except UnsafeURLError as exc:
                if record_stats:
                    self.stats["urls_blocked"] += 1
                return PolicyDecision(allowed=False, mode=self.mode, host=host, reason=str(exc))

        blocked_rule = _find_matching_rule(host, self.blocked_domains)
        if blocked_rule:
            if for_fetch and record_stats:
                self.stats["urls_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                host=host,
                matched_rule=blocked_rule,
                reason=f"Website '{host}' is blocked by rule '{blocked_rule}'.",
            )

        if not self.network_enabled:
            if for_fetch and record_stats:
                self.stats["urls_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                host=host,
                reason="Network access is disabled (`tools.network_enabled: false`).",
            )

        if for_fetch and not self.enforce_on_fetch:
            return PolicyDecision(allowed=True, mode=self.mode, host=host, matched_rule="fetch-exempt")

        if self.mode == "off":
            if for_fetch and record_stats:
                self.stats["urls_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                host=host,
                reason=f"External website '{host}' blocked while Websearch Mode is 'off'.",
            )

        if self.mode == "on":
            return PolicyDecision(allowed=True, mode=self.mode, host=host, matched_rule="all-public-web")

        allowlist = self.active_allowlist()
        if not allowlist:
            if for_fetch and record_stats:
                self.stats["urls_blocked"] += 1
            return PolicyDecision(
                allowed=False,
                mode=self.mode,
                host=host,
                reason=(
                    f"Website '{host}' blocked: Selected Websearch has no allowed domains configured."
                ),
            )

        matched = _find_matching_rule(host, allowlist)
        if matched:
            return PolicyDecision(allowed=True, mode=self.mode, host=host, matched_rule=matched)

        if for_fetch and record_stats:
            self.stats["urls_blocked"] += 1
        mode_desc = "curated Safe Websearch websites" if self.mode == "safe" else "your Selected Websearch allowlist"
        return PolicyDecision(
            allowed=False,
            mode=self.mode,
            host=host,
            reason=f"Website '{host}' is not in {mode_desc} (websearch mode: '{self.mode}').",
        )

    def filter_search_items(self, items: list[dict[str, Any]], *, url_key: str = "url") -> tuple[list[dict[str, Any]], int]:
        """Filter search result dicts cleanly, counting stripped disallowed URLs."""
        kept: list[dict[str, Any]] = []
        filtered = 0
        for item in items:
            raw_url = str(item.get(url_key) or "").strip()
            decision = self.is_url_allowed(raw_url, for_fetch=False, check_ssrf=False)
            if decision.allowed:
                kept.append(item)
            else:
                filtered += 1
        if filtered:
            self.stats["results_filtered"] += filtered
        return kept, filtered

    def system_prompt_note(self) -> str:
        """Concise runtime guidance for the LLM reflecting the active policy."""
        if not self.network_enabled or self.mode == "off":
            return (
                "[Websearch Safety Policy: OFF] Web search is disabled by user settings. "
                "Do not attempt web search tools; answer from local files, memory, and workspace context."
            )
        if self.mode == "safe":
            return (
                "[Websearch Safety Policy: SAFE] Only curated trusted websites are permitted "
                "(e.g. wikipedia.org, docs.python.org, developer.mozilla.org, github.com, stackoverflow.com, "
                "arxiv.org, nih.gov, nasa.gov). Untrusted domains are filtered out."
            )
        if self.mode == "selected":
            if not self.allowed_domains:
                return (
                    "[Websearch Safety Policy: SELECTED (EMPTY)] No websites are currently in the user's "
                    "allowlist, so web searches are blocked until websites are added in Settings."
                )
            sites = ", ".join(self.allowed_domains[:15])
            extra = f" (+{len(self.allowed_domains) - 15} more)" if len(self.allowed_domains) > 15 else ""
            return (
                f"[Websearch Safety Policy: SELECTED] Only access or cite websites matching: "
                f"{sites}{extra}."
            )
        return ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "allowed_domains": list(self.allowed_domains),
            "blocked_domains": list(self.blocked_domains),
            "enforce_on_fetch": self.enforce_on_fetch,
            "network_enabled": self.network_enabled,
            "safe_domains": list(SAFE_WEBSEARCH_DOMAINS),
            "safe_categories": SAFE_WEBSEARCH_CATEGORIES,
            "selected_presets": SELECTED_WEBSITE_PRESETS,
            "mode_info": WEBSEARCH_MODE_INFO,
            "stats": dict(self.stats),
        }
