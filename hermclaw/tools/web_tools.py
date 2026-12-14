"""Web search, URL reader, readability extraction, and scraping tools.

Enforces the unified WebSearchPolicy (`off` | `on` | `safe` | `selected`)
alongside SSRF / URL-safety validation across every web access backend.
"""

from __future__ import annotations

import os
import re
from typing import Any, Optional
from urllib.parse import quote_plus, urljoin, urlparse

import httpx
import structlog

from hermclaw.security.url_safety import UnsafeURLError, validate_url
from hermclaw.security.web_policy import WebSearchPolicy
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

logger = structlog.get_logger(__name__)


def _check_fetch_url(
    url: str,
    policy: Optional[WebSearchPolicy],
    *,
    record_stats: bool = True,
) -> Optional[str]:
    """Validate URL against WebSearchPolicy + SSRF guards. Returns error message or None."""
    if policy is not None:
        decision = policy.is_url_allowed(
            url, for_fetch=True, check_ssrf=True, record_stats=record_stats
        )
        return None if decision.allowed else decision.reason
    try:
        validate_url(url, allow_private=False)
        return None
    except UnsafeURLError as exc:
        return str(exc)


def _check_redirect_response(
    resp: Any,
    original_url: str,
    policy: Optional[WebSearchPolicy],
) -> Optional[str]:
    """Verify final HTTP redirect destination when response exposes a real URL host."""
    resp_url = getattr(resp, "url", None)
    if resp_url is None or not isinstance(getattr(resp_url, "host", None), str):
        return None
    final_url = str(resp_url)
    if final_url and final_url != original_url:
        err = _check_fetch_url(final_url, policy, record_stats=True)
        if err:
            return f"Redirect blocked: {err}"
    return None


async def _safe_http_get(
    url: str,
    policy: Optional[WebSearchPolicy],
    *,
    headers: dict[str, str],
    timeout: float = 20.0,
    max_redirects: int = 5,
) -> tuple[Optional[Any], Optional[str]]:
    """Perform HTTP GET validating every redirect hop *before* following it (prevents SSRF via 302)."""
    cur_url = url
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        for _ in range(max_redirects + 1):
            resp = await client.get(cur_url, headers=headers)
            status = int(getattr(resp, "status_code", 200) or 200)
            if status in (301, 302, 303, 307, 308):
                loc = (getattr(resp, "headers", None) or {}).get("location") or (getattr(resp, "headers", None) or {}).get("Location")
                if not loc:
                    return resp, None
                next_url = urljoin(cur_url, str(loc))
                err = _check_fetch_url(next_url, policy, record_stats=True)
                if err:
                    return None, f"Redirect blocked: {err}"
                cur_url = next_url
                continue
            resp.raise_for_status()
            redir_err = _check_redirect_response(resp, cur_url, policy)
            if redir_err:
                return None, redir_err
            return resp, None
    return None, "Too many HTTP redirects."


def _extract_item_url(record: dict[str, Any], key_url: list[str]) -> str:
    for k in key_url:
        if k in record and record[k]:
            return str(record[k]).strip()
    return ""


def _extract_item_text(record: dict[str, Any], keys: list[str], default: str = "") -> str:
    for k in keys:
        if k in record and record[k]:
            return str(record[k]).strip()
    return default


def _filter_and_dedup_items(
    raw_items: list[dict[str, str]],
    num: int,
    policy: Optional[WebSearchPolicy],
) -> tuple[list[dict[str, str]], int]:
    """Filter search results through WebSearchPolicy and deduplicate URLs."""
    items = list(raw_items)
    filtered_count = 0
    if policy is not None:
        items, filtered_count = policy.filter_search_items(items, url_key="url")

    deduped: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in items:
        u = (item.get("url") or "").strip()
        if u and u in seen_urls:
            continue
        if u:
            seen_urls.add(u)
        deduped.append(item)
        if len(deduped) >= num:
            break
    return deduped, filtered_count


def _format_search_items(items: list[dict[str, str]]) -> str:
    parts = []
    for i, item in enumerate(items, 1):
        title = item.get("title") or "No title"
        url = item.get("url") or "N/A"
        snippet = item.get("snippet") or ""
        parts.append(f"{i}. **{title}**\n   URL: {url}\n   {snippet}".rstrip())
    return "\n\n".join(parts)


class WebSearchTool(ToolABC):
    """Search the web (free, no API key required).

    Backends tried in order:
    0. Brave Search API (when BRAVE_API_KEY is set)
    1. ddgs library (pip install ddgs) — uses DuckDuckGo/Bing
    2. Direct Bing HTML scraping — always available
    3. DuckDuckGo HTML lite — secondary fallback
    """

    def __init__(self, web_policy: Optional[WebSearchPolicy] = None) -> None:
        self._web_policy = web_policy

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_search",
            description=(
                "Search the web for information. Returns a list of search results with "
                "titles, URLs, and snippets. Use this when you need current information, "
                "facts, documentation, or anything you don't already know."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search query."},
                    "num_results": {"type": "integer", "description": "Number of results to return (default 5, max 10)."},
                },
                "required": ["query"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        query = args["query"]
        num = min(max(int(args.get("num_results", 5) or 5), 1), 10)
        policy = self._web_policy

        if policy is not None:
            decision = policy.check_search(query, record_stats=True)
            if not decision.allowed:
                return ToolResult(
                    ok=False,
                    output="",
                    error=decision.reason,
                    metadata={"mode": decision.mode, "blocked": True},
                )

        safesearch = "strict" if (policy is not None and policy.mode == "safe") else "moderate"
        fetch_num = min(max(num * 2, 10), 20) if (policy is not None and policy.mode in ("safe", "selected")) else num

        primary_query = policy.scope_query(query) if policy is not None else query
        raw_items = await self._run_backends(primary_query, fetch_num, safesearch=safesearch)
        kept, filtered_count = _filter_and_dedup_items(raw_items, num, policy)

        # In Safe Websearch mode, if an unscoped query mostly returned untrusted
        # sites, run a curated safe-domain scoped pass to maximize signal.
        if policy is not None and policy.mode == "safe" and len(kept) < min(2, num):
            for scoped_q in policy.safe_fallback_scoped_queries(query):
                if scoped_q == primary_query:
                    continue
                extra_raw = await self._run_backends(scoped_q, fetch_num, safesearch=safesearch)
                extra_kept, extra_filtered = _filter_and_dedup_items(
                    kept + extra_raw, num, policy
                )
                kept = extra_kept
                filtered_count += extra_filtered
                if len(kept) >= num:
                    break

        if kept:
            return ToolResult(
                ok=True,
                output=_format_search_items(kept),
                metadata={
                    "mode": policy.mode if policy else "on",
                    "returned_count": len(kept),
                    "filtered_count": filtered_count,
                },
            )

        if policy is not None and filtered_count > 0:
            return ToolResult(
                ok=True,
                output=(
                    f"No search results matched the active Websearch Safety policy "
                    f"('{policy.mode}'; {filtered_count} result(s) from unapproved websites were filtered out). "
                    "Try refining your query or updating allowed websites in Settings."
                ),
                metadata={"mode": policy.mode, "returned_count": 0, "filtered_count": filtered_count},
            )

        return ToolResult(
            ok=True,
            output="No search results found. Try rephrasing your query or using url_read to fetch a specific URL.",
            metadata={"mode": policy.mode if policy else "on", "returned_count": 0, "filtered_count": 0},
        )

    async def _run_backends(self, query: str, num: int, *, safesearch: str = "moderate") -> list[dict[str, str]]:
        for backend in (self._try_brave, self._try_ddgs, self._try_bing_scrape, self._try_ddg_lite):
            items = await backend(query, num, safesearch=safesearch)
            if items:
                return items
        return []

    async def _try_brave(self, query: str, num: int, *, safesearch: str = "moderate") -> list[dict[str, str]]:
        """Try Brave Search API (requires BRAVE_API_KEY env var)."""
        api_key = os.environ.get("BRAVE_API_KEY")
        if not api_key:
            return []
        try:
            params: dict[str, Any] = {"q": query, "count": num}
            if safesearch == "strict":
                params["safesearch"] = "strict"
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    params=params,
                    headers={
                        "Accept": "application/json",
                        "Accept-Encoding": "gzip",
                        "X-Subscription-Token": api_key,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            items: list[dict[str, str]] = []
            for r in data.get("web", {}).get("results", [])[:num]:
                url = str(r.get("url") or "").strip()
                if not url:
                    continue
                items.append({
                    "title": str(r.get("title") or "No title").strip(),
                    "url": url,
                    "snippet": str(r.get("description") or "No description").strip(),
                })
            return items
        except Exception as exc:
            logger.debug("web_search.brave_failed", error=str(exc)[:100])
            return []

    async def _try_ddgs(self, query: str, num: int, *, safesearch: str = "moderate") -> list[dict[str, str]]:
        """Try the ddgs library (new name for duckduckgo-search)."""
        try:
            try:
                from ddgs import DDGS
            except ImportError:
                try:
                    from duckduckgo_search import DDGS
                except ImportError:
                    return []

            import asyncio

            def _search():
                try:
                    return list(DDGS().text(query, max_results=num, safesearch=safesearch))
                except TypeError:
                    return list(DDGS().text(query, max_results=num))
                except Exception:
                    return []

            results = await asyncio.get_event_loop().run_in_executor(None, _search)
            if not results:
                return []

            items: list[dict[str, str]] = []
            for r in results:
                url = _extract_item_url(r, ["href", "link", "url"])
                if not url:
                    continue
                items.append({
                    "title": str(r.get("title") or "No title").strip(),
                    "url": url,
                    "snippet": _extract_item_text(r, ["body", "snippet"], default="No description"),
                })
            return items
        except Exception as exc:
            logger.debug("web_search.ddgs_failed", error=str(exc)[:100])
            return []

    async def _try_bing_scrape(self, query: str, num: int, *, safesearch: str = "moderate") -> list[dict[str, str]]:
        """Scrape Bing search results directly."""
        try:
            adlt = "&adlt=strict" if safesearch == "strict" else ""
            url = f"https://www.bing.com/search?q={quote_plus(query)}&count={num}{adlt}"
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(url, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "en-US,en;q=0.9",
                })
                resp.raise_for_status()
                html = resp.text

            items: list[dict[str, str]] = []
            algo_pattern = re.compile(r'<li[^>]*class="b_algo"[^>]*>(.*?)</li>', re.DOTALL)
            title_link_pattern = re.compile(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', re.DOTALL)
            snippet_pattern = re.compile(r'<p[^>]*>(.*?)</p>', re.DOTALL)

            blocks = algo_pattern.findall(html)
            for block in blocks[:num]:
                title_match = title_link_pattern.search(block)
                snippet_match = snippet_pattern.search(block)
                if title_match:
                    href = title_match.group(1)
                    title = re.sub(r'<[^>]+>', '', title_match.group(2)).strip()
                    snippet = re.sub(r'<[^>]+>', '', snippet_match.group(1)).strip() if snippet_match else ""
                    items.append({"title": title or "No title", "url": href, "snippet": snippet})

            if not items:
                alt_pattern = re.compile(
                    r'<h2[^>]*>\s*<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', re.DOTALL
                )
                matches = alt_pattern.findall(html)
                for href, title in matches[:num]:
                    title_clean = re.sub(r'<[^>]+>', '', title).strip()
                    if title_clean and not href.startswith("https://www.bing.com"):
                        items.append({"title": title_clean, "url": href, "snippet": ""})

            return items
        except Exception as exc:
            logger.debug("web_search.bing_scrape_failed", error=str(exc)[:100])
            return []

    async def _try_ddg_lite(self, query: str, num: int, *, safesearch: str = "moderate") -> list[dict[str, str]]:
        """Scrape DuckDuckGo HTML lite version."""
        try:
            url = f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}"
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(url, headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                })
                resp.raise_for_status()
                text = resp.text

            items: list[dict[str, str]] = []
            link_pattern = re.compile(
                r'<a[^>]+rel="nofollow"[^>]+href="([^"]+)"[^>]*>\s*(.*?)\s*</a>', re.DOTALL
            )
            snippet_pattern = re.compile(
                r'<td[^>]*class="result-snippet"[^>]*>(.*?)</td>', re.DOTALL
            )

            links = link_pattern.findall(text)
            snippets = snippet_pattern.findall(text)

            for i, (href, title) in enumerate(links[:num]):
                title_clean = re.sub(r'<[^>]+>', '', title).strip()
                snippet = re.sub(r'<[^>]+>', '', snippets[i]).strip() if i < len(snippets) else ""
                items.append({"title": title_clean or "No title", "url": href, "snippet": snippet})

            return items
        except Exception as exc:
            logger.debug("web_search.ddg_lite_failed", error=str(exc)[:100])
            return []

    @staticmethod
    def _format_results(results: list, key_title: str,
                        key_url: list[str], key_snippet: list[str]) -> ToolResult:
        """Format search result dicts into readable text."""
        items: list[dict[str, str]] = []
        for r in results:
            items.append({
                "title": str(r.get(key_title, "No title")),
                "url": _extract_item_url(r, key_url) or "N/A",
                "snippet": _extract_item_text(r, key_snippet, default="No description"),
            })
        return ToolResult(ok=True, output=_format_search_items(items))


class UrlReadTool(ToolABC):
    """Fetch and extract readable text from a URL."""

    def __init__(self, web_policy: Optional[WebSearchPolicy] = None) -> None:
        self._web_policy = web_policy

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="url_read",
            description=(
                "Fetch a web page and extract its readable text content. "
                "Use this to read documentation, articles, or any web page content. "
                "Returns plain text stripped of HTML tags."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to fetch and read."},
                },
                "required": ["url"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        url = args["url"]
        err = _check_fetch_url(url, self._web_policy)
        if err:
            return ToolResult(ok=False, output="", error=err)

        try:
            resp, err_msg = await _safe_http_get(
                url,
                self._web_policy,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                timeout=20.0,
            )
            if err_msg or resp is None:
                return ToolResult(ok=False, output="", error=err_msg or "Failed to fetch URL.")
            html = resp.text

            # Simple HTML to text conversion
            text = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE)
            text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE)
            text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
            text = re.sub(r'</(p|div|h[1-6]|li|tr)>', '\n', text, flags=re.IGNORECASE)
            text = re.sub(r'<[^>]+>', '', text)
            import html as html_mod
            text = html_mod.unescape(text)
            lines = [line.strip() for line in text.splitlines()]
            text = "\n".join(line for line in lines if line)

            if len(text) > 8000:
                text = text[:8000] + "\n\n... [truncated]"

            return ToolResult(ok=True, output=f"[{url}]\n\n{text}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Error fetching URL: {exc}")


# ---------------------------------------------------------------------------
# Web Readability Tool (Mozilla Readability / Markdown Extraction)
# ---------------------------------------------------------------------------


class WebReadabilityTool(ToolABC):
    """Extract clean, distraction-free markdown article content from any webpage."""

    def __init__(self, web_policy: Optional[WebSearchPolicy] = None) -> None:
        self._web_policy = web_policy

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_readability",
            description=(
                "Extract clean, distraction-free Markdown article content from a web page. "
                "Strips navigation menus, ads, headers, footers, and sidebars, returning "
                "the main article text formatted in Markdown with title and reading time."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The URL to extract article content from."},
                },
                "required": ["url"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        url = args["url"]
        err = _check_fetch_url(url, self._web_policy)
        if err:
            return ToolResult(ok=False, output="", error=err)

        try:
            resp, err_msg = await _safe_http_get(
                url,
                self._web_policy,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"},
                timeout=25.0,
            )
            if err_msg or resp is None:
                return ToolResult(ok=False, output="", error=err_msg or "Failed to fetch URL.")
            html = resp.text

            title_match = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE | re.DOTALL)
            title = title_match.group(1).strip() if title_match else "Untitled Document"

            author_match = re.search(r'<meta[^>]*name=["\']author["\'][^>]*content=["\']([^"\']+)["\']', html, re.IGNORECASE)
            author = author_match.group(1) if author_match else "Unknown"

            cleaned = re.sub(r'<(script|style|nav|header|footer|aside|form|button|noscript|svg)[^>]*>.*?</\1>', '', html, flags=re.DOTALL | re.IGNORECASE)

            article_match = re.search(r'<article[^>]*>(.*?)</article>', cleaned, re.DOTALL | re.IGNORECASE)
            if not article_match:
                article_match = re.search(r'<main[^>]*>(.*?)</main>', cleaned, re.DOTALL | re.IGNORECASE)
            content_html = article_match.group(1) if article_match else cleaned

            md = content_html
            md = re.sub(r'<h1[^>]*>(.*?)</h1>', r'\n# \1\n', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<h2[^>]*>(.*?)</h2>', r'\n## \1\n', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<h3[^>]*>(.*?)</h3>', r'\n### \1\n', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<h[4-6][^>]*>(.*?)</h[4-6]>', r'\n#### \1\n', md, flags=re.DOTALL | re.IGNORECASE)

            md = re.sub(r'<strong[^>]*>(.*?)</strong>', r'**\1**', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<b[^>]*>(.*?)</b>', r'**\1**', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<em[^>]*>(.*?)</em>', r'*\1*', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<i[^>]*>(.*?)</i>', r'*\1*', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<blockquote[^>]*>(.*?)</blockquote>', r'\n> \1\n', md, flags=re.DOTALL | re.IGNORECASE)

            md = re.sub(r'<pre><code[^>]*>(.*?)</code></pre>', r'\n```\n\1\n```\n', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'<code[^>]*>(.*?)</code>', r'`\1`', md, flags=re.DOTALL | re.IGNORECASE)

            md = re.sub(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', r'[\2](\1)', md, flags=re.DOTALL | re.IGNORECASE)

            md = re.sub(r'<li[^>]*>(.*?)</li>', r'\n- \1', md, flags=re.DOTALL | re.IGNORECASE)
            md = re.sub(r'</?(p|div|br\s*/?)>', '\n\n', md, flags=re.IGNORECASE)

            md = re.sub(r'<[^>]+>', '', md)
            import html as html_mod
            md = html_mod.unescape(md)

            lines = [line_text.strip() for line_text in md.splitlines()]
            body_text = "\n".join(lines)
            body_text = re.sub(r'\n{3,}', '\n\n', body_text).strip()

            word_count = len(body_text.split())
            read_time = max(1, round(word_count / 200))

            if len(body_text) > 12000:
                body_text = body_text[:12000] + "\n\n... [article truncated for context budget]"

            output = (
                f"# {title}\n\n"
                f"**URL:** {url} | **Author:** {author} | **Read Time:** ~{read_time} min ({word_count} words)\n\n"
                f"---\n\n"
                f"{body_text}"
            )
            return ToolResult(ok=True, output=output)
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Readability extraction error: {exc}")


# ---------------------------------------------------------------------------
# Firecrawl Scraping & Crawling Tool
# ---------------------------------------------------------------------------


class FirecrawlScrapeTool(ToolABC):
    """Scrape or crawl websites with Firecrawl or built-in recursive crawler."""

    def __init__(self, web_policy: Optional[WebSearchPolicy] = None) -> None:
        self._web_policy = web_policy

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="firecrawl_scrape",
            description=(
                "Deep scrape or crawl web pages into structured Markdown and sitemaps. "
                "Supports Firecrawl API (via FIRECRAWL_API_KEY) with built-in multi-page crawler fallback. "
                "Actions: scrape (single page deep markdown), crawl (site hierarchy & sub-pages)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Target website URL."},
                    "action": {
                        "type": "string",
                        "enum": ["scrape", "crawl"],
                        "description": "Scrape single URL or crawl site hierarchy. Default: scrape.",
                    },
                    "max_depth": {"type": "integer", "description": "Maximum crawl depth (default 2, max 5)."},
                    "limit": {"type": "integer", "description": "Maximum pages to crawl (default 5, max 20)."},
                },
                "required": ["url"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        url = args["url"]
        action = args.get("action", "scrape")
        max_depth = min(args.get("max_depth", 2), 5)
        limit = min(args.get("limit", 5), 20)

        err = _check_fetch_url(url, self._web_policy)
        if err:
            return ToolResult(ok=False, output="", error=err)

        firecrawl_key = os.environ.get("FIRECRAWL_API_KEY")
        if firecrawl_key:
            try:
                endpoint = "https://api.firecrawl.dev/v1/scrape" if action == "scrape" else "https://api.firecrawl.dev/v1/crawl"
                payload: dict[str, Any] = {"url": url}
                if action == "crawl":
                    payload["limit"] = limit
                    payload["maxDepth"] = max_depth

                async with httpx.AsyncClient(timeout=45.0) as client:
                    resp = await client.post(
                        endpoint,
                        headers={"Authorization": f"Bearer {firecrawl_key}", "Content-Type": "application/json"},
                        json=payload,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    if action == "scrape":
                        md = data.get("data", {}).get("markdown", "")
                        return ToolResult(ok=True, output=f"🕷️ Firecrawl Scrape ({url}):\n\n{md[:6000]}")
                    else:
                        crawl_id = data.get("id", "done")
                        return ToolResult(ok=True, output=f"🕷️ Firecrawl Crawl started: Job ID {crawl_id} for {url}")
            except Exception as exc:
                logger.debug("firecrawl.api_failed", error=str(exc))

        try:
            resp, err_msg = await _safe_http_get(
                url,
                self._web_policy,
                headers={"User-Agent": "HermClaw-WebCrawler/1.0"},
                timeout=20.0,
            )
            if err_msg or resp is None:
                return ToolResult(ok=False, output="", error=err_msg or "Failed to fetch URL.")
            html = resp.text

            parsed_root = urlparse(url)
            base_domain = parsed_root.netloc

            found_links = set(re.findall(r'href=["\']([^"\'#]+)["\']', html))
            same_domain_links = []
            for link in found_links:
                full_link = urljoin(url, link)
                p = urlparse(full_link)
                if p.netloc == base_domain and p.scheme in ("http", "https"):
                    if self._web_policy is None or self._web_policy.is_url_allowed(
                        full_link, for_fetch=True, record_stats=False
                    ).allowed:
                        same_domain_links.append(full_link)

            unique_links = sorted(list(set(same_domain_links)))[:limit]

            readability_tool = WebReadabilityTool(web_policy=self._web_policy)
            page_res = await readability_tool.execute({"url": url})
            main_markdown = page_res.output if page_res.ok else "Failed to parse main page."

            if action == "scrape":
                return ToolResult(
                    ok=True,
                    output=(
                        f"🕷️ Scrape Result: {url}\n\n"
                        f"{main_markdown[:5000]}\n\n"
                        f"--- Discovered Internal Links ({len(unique_links)}):\n"
                        + "\n".join(f"- {link}" for link in unique_links[:10])
                    ),
                )
            else:
                sitemap_tree = [f"🕷️ Site Hierarchy for {base_domain}:"]
                sitemap_tree.append(f"└── 🏠 {url} (Root)")
                for lk in unique_links:
                    path = urlparse(lk).path or "/"
                    sitemap_tree.append(f"    ├── 📄 {path} -> {lk}")

                return ToolResult(ok=True, output="\n".join(sitemap_tree))

        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Crawler error: {exc}")

