"""Tests for Websearch Safety Mode (`off` | `on` | `safe` | `selected`),
enforcement across tools/dispatcher/agent loop, config persistence, and Dashboard API/UI.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from hermclaw.brain.agent_loop import HermclawAgent
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.parallel_exec import ToolResultCache, execute_tool_batch
from hermclaw.brain.profiles import IdentityFiles, ProfileManager
from hermclaw.brain.transports.fake import FakeTransport, text_response
from hermclaw.config import HermclawConfig, ModelConfig, load_config
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.runtime import build_agent_runtime
from hermclaw.security.web_policy import (
    SAFE_WEBSEARCH_DOMAINS,
    WebSearchPolicy,
    domain_matches_rule,
    normalize_domain_entry,
    normalize_domain_list,
)
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher
from hermclaw.tools.browser_tool import BrowserTool
from hermclaw.tools.media_extra import ExaSearchTool, TavilySearchTool
from hermclaw.tools.web_tools import (
    FirecrawlScrapeTool,
    UrlReadTool,
    WebReadabilityTool,
    WebSearchTool,
)


# ---------------------------------------------------------------------------
# 1. Domain Normalization & Policy Modes
# ---------------------------------------------------------------------------


def test_normalize_domain_entries_and_matching() -> None:
    assert normalize_domain_entry("https://docs.python.org/3/library/asyncio.html") == "docs.python.org"
    assert normalize_domain_entry("www.wikipedia.org/") == "wikipedia.org"
    assert normalize_domain_entry("*.edu") == "*.edu"

    norm = normalize_domain_list("https://github.com/org, docs.python.org\nhttps://www.arxiv.org")
    assert norm == ["github.com", "docs.python.org", "arxiv.org"]

    assert domain_matches_rule("en.wikipedia.org", "wikipedia.org") is True
    assert domain_matches_rule("wikipedia.org", "wikipedia.org") is True
    assert domain_matches_rule("notwikipedia.org", "wikipedia.org") is False
    assert domain_matches_rule("cs.stanford.edu", "*.edu") is True
    assert domain_matches_rule("stanford.com", "*.edu") is False

    for bad in ("", "*", "http://127.0.0.1/test", "localhost", "192.168.1.5", "not a domain!"):
        with pytest.raises(ValueError):
            normalize_domain_entry(bad)


def test_policy_four_modes_and_overrides() -> None:
    # 1. OFF mode
    p_off = WebSearchPolicy(mode="off")
    assert p_off.check_search("python async").allowed is False
    assert p_off.is_url_allowed("https://wikipedia.org", for_fetch=True).allowed is False
    assert p_off.is_url_allowed("http://localhost:5173", for_fetch=True, allow_local_preview=True).allowed is True

    # 2. ON mode + blocked override + SSRF protection
    p_on = WebSearchPolicy(mode="on", blocked_domains=["blocked-site.com"])
    assert p_on.check_search("anything").allowed is True
    assert p_on.is_url_allowed("https://docs.python.org", for_fetch=True).allowed is True
    assert p_on.is_url_allowed("https://sub.blocked-site.com/page", for_fetch=True).allowed is False
    assert p_on.is_url_allowed("http://169.254.169.254/latest/meta-data", for_fetch=True, check_ssrf=True).allowed is False

    from hermclaw.security.url_safety import is_safe_url
    assert is_safe_url("http://[64:ff9b::4ba:9dc0]/") is True   # NAT64 embedding public 4.186.157.192
    assert is_safe_url("http://[64:ff9b::7f00:1]/") is False   # NAT64 embedding loopback 127.0.0.1

    # 3. SAFE mode
    p_safe = WebSearchPolicy(mode="safe", blocked_domains=["bbc.com"])
    assert "wikipedia.org" in SAFE_WEBSEARCH_DOMAINS
    assert p_safe.is_url_allowed("https://en.wikipedia.org/wiki/Python", for_fetch=True).allowed is True
    assert p_safe.is_url_allowed("https://docs.python.org/3/", for_fetch=True).allowed is True
    assert p_safe.is_url_allowed("https://random-untrusted-blog.xyz/post", for_fetch=True).allowed is False
    assert p_safe.is_url_allowed("https://www.bbc.com/news", for_fetch=True).allowed is False  # blocklist wins
    assert p_safe.check_search("python site:random-untrusted.xyz").allowed is False

    # 4. SELECTED mode
    p_sel_empty = WebSearchPolicy(mode="selected", allowed_domains=[])
    assert p_sel_empty.check_search("python").allowed is False

    p_sel = WebSearchPolicy(mode="selected", allowed_domains=["docs.python.org", "*.edu"])
    assert p_sel.check_search("asyncio").allowed is True
    assert "site:docs.python.org" in p_sel.scope_query("asyncio")
    assert "site:edu" in p_sel.scope_query("asyncio")
    assert p_sel.check_search("asyncio site:evil.com").allowed is False
    assert p_sel.is_url_allowed("https://docs.python.org/3/", for_fetch=True).allowed is True
    assert p_sel.is_url_allowed("https://mit.edu/research", for_fetch=True).allowed is True
    assert p_sel.is_url_allowed("https://en.wikipedia.org/wiki/Python", for_fetch=True).allowed is False


# ---------------------------------------------------------------------------
# 2. Dispatcher & Web Tool Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatcher_enforces_websearch_modes_across_tools() -> None:
    policy = WebSearchPolicy(mode="off")
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), web_policy=policy)
    disp.register(WebSearchTool(web_policy=policy))
    disp.register(UrlReadTool(web_policy=policy))
    disp.register(WebReadabilityTool(web_policy=policy))
    disp.register(FirecrawlScrapeTool(web_policy=policy))
    disp.register(BrowserTool(web_policy=policy))

    for tool_name, args in [
        ("web_search", {"query": "latest news"}),
        ("url_read", {"url": "https://example.com"}),
        ("web_readability", {"url": "https://example.com"}),
        ("firecrawl_scrape", {"url": "https://example.com", "action": "scrape"}),
        ("browser", {"action": "navigate", "url": "https://example.com"}),
    ]:
        res = await disp.dispatch(tool_name, args)
        assert res.ok is False
        assert res.metadata.get("blocked_by") == "web_policy"

    assert policy.stats["searches_blocked"] == 1
    assert policy.stats["urls_blocked"] == 4

    # If enforce_on_fetch=False, web_search stays blocked in 'off' mode,
    # while explicit URL fetch is permitted unless blocked explicitly.
    policy.update(mode="off", enforce_on_fetch=False)
    res_search = await disp.dispatch("web_search", {"query": "hello"})
    assert res_search.ok is False
    mock_resp = MagicMock(text="<html><body><p>OK</p></body></html>", status_code=200)
    mock_resp.url = httpx.URL("https://example.com/")
    mock_resp.raise_for_status = MagicMock()
    with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=mock_resp)):
        res_fetch = await disp.dispatch("url_read", {"url": "https://example.com/"})
        assert res_fetch.ok is True


@pytest.mark.asyncio
async def test_web_search_filters_disallowed_results_in_safe_and_selected() -> None:
    policy = WebSearchPolicy(mode="selected", allowed_domains=["docs.python.org"])
    tool = WebSearchTool(web_policy=policy)

    fake_items = [
        {"title": "Untrusted Blog", "url": "https://random-blog.example/async", "snippet": "bad"},
        {"title": "Python Asyncio", "url": "https://docs.python.org/3/library/asyncio.html", "snippet": "official"},
        {"title": "Wiki Async", "url": "https://en.wikipedia.org/wiki/Async", "snippet": "wiki"},
    ]

    with patch.object(tool, "_run_backends", new=AsyncMock(return_value=fake_items)):
        res = await tool.execute({"query": "asyncio", "num_results": 5})

    assert res.ok is True
    assert "docs.python.org" in res.output
    assert "random-blog.example" not in res.output
    assert "wikipedia.org" not in res.output
    assert res.metadata["filtered_count"] == 2
    assert res.metadata["returned_count"] == 1

    # Switch live to safe mode: wikipedia.org now allowed, random-blog still stripped.
    policy.update(mode="safe")
    with patch.object(tool, "_run_backends", new=AsyncMock(return_value=fake_items)):
        res_safe = await tool.execute({"query": "asyncio", "num_results": 5})

    assert res_safe.ok is True
    assert "docs.python.org" in res_safe.output
    assert "wikipedia.org" in res_safe.output
    assert "random-blog.example" not in res_safe.output


@pytest.mark.asyncio
async def test_redirect_to_disallowed_domain_blocked_on_fetch() -> None:
    policy = WebSearchPolicy(mode="selected", allowed_domains=["github.com"])
    tool = UrlReadTool(web_policy=policy)

    redirected_resp = MagicMock(text="<html>secret</html>", status_code=200)
    redirected_resp.url = httpx.URL("https://evil-phish.example/login")
    redirected_resp.raise_for_status = MagicMock()

    with patch.object(httpx.AsyncClient, "get", new=AsyncMock(return_value=redirected_resp)):
        res = await tool.execute({"url": "https://github.com/redirect"})

    assert res.ok is False
    assert "Redirect blocked" in (res.error or "")


@pytest.mark.asyncio
async def test_exa_and_tavily_respect_web_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXA_API_KEY", "exa-fake")
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-fake")

    policy = WebSearchPolicy(mode="selected", allowed_domains=["arxiv.org"])
    exa = ExaSearchTool(web_policy=policy)
    tavily = TavilySearchTool(web_policy=policy)

    captured_payloads: list[dict] = []

    async def _fake_post(self, url, **kwargs):
        captured_payloads.append(kwargs.get("json", {}))
        m = MagicMock()
        m.raise_for_status = MagicMock()
        if "exa" in url:
            m.json.return_value = {
                "results": [
                    {"title": "Paper", "url": "https://arxiv.org/abs/1234", "text": "good"},
                    {"title": "Noise", "url": "https://spam.example/x", "text": "bad"},
                ]
            }
        else:
            m.json.return_value = {
                "answer": "Summary",
                "results": [
                    {"title": "Paper", "url": "https://arxiv.org/abs/1234", "content": "good"},
                    {"title": "Noise", "url": "https://spam.example/x", "content": "bad"},
                ],
            }
        return m

    with patch.object(httpx.AsyncClient, "post", new=_fake_post):
        exa_res = await exa.execute({"query": "transformers"})
        tav_res = await tavily.execute({"query": "transformers"})

    assert exa_res.ok and "arxiv.org" in exa_res.output and "spam.example" not in exa_res.output
    assert tav_res.ok and "arxiv.org" in tav_res.output and "spam.example" not in tav_res.output
    assert captured_payloads[0]["includeDomains"] == ["arxiv.org"]
    assert captured_payloads[1]["include_domains"] == ["arxiv.org"]

    policy.update(mode="off")
    assert (await exa.execute({"query": "transformers"})).ok is False
    assert (await tavily.execute({"query": "transformers"})).ok is False


# ---------------------------------------------------------------------------
# 3. AgentLoop & Session Cache Invalidation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_loop_hides_disabled_search_and_invalidates_cache(tmp_path: Path) -> None:
    pm = ProfileManager(home=tmp_path)
    paths = pm.ensure_profile("default")
    store = MemoryStore(paths.state_db)
    identity = IdentityFiles(paths)
    skills = SkillRegistry(directory=paths.skills_dir)
    skills.load()

    policy = WebSearchPolicy(mode="on")
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), web_policy=policy)
    disp.register(WebSearchTool(web_policy=policy))

    transport = FakeTransport(responses=[text_response("Done without search.")])
    agent = HermclawAgent(
        profile="default",
        memory_store=store,
        identity_files=identity,
        skill_registry=skills,
        tool_dispatcher=disp,
        transport=transport,
        model_config=ModelConfig(provider="anthropic", model_name="fake", api_key_env="ANTHROPIC_API_KEY"),
    )

    # Cache a search result under mode="on"
    cache = ToolResultCache()
    calls = [{"id": "1", "name": "web_search", "arguments": {"query": "hermclaw"}}]
    with patch.object(WebSearchTool, "_run_backends", new=AsyncMock(return_value=[
        {"title": "Result", "url": "https://example.com", "snippet": "ok"}
    ])):
        first = await execute_tool_batch(disp, calls, cache=cache)
        assert first.results[0]["result"].ok is True
        second = await execute_tool_batch(disp, calls, cache=cache)
        assert second.cache_hits == 1

    # Switch live to OFF -> cached web entry invalidated AND next call denied
    policy.update(mode="off")
    after_off = await execute_tool_batch(disp, calls, cache=cache)
    assert after_off.results[0]["result"].ok is False

    # Turn prompt hides web_search from model and adds policy notice
    sid = store.create_session(channel="cli", model="fake", title="test")
    await agent.run_turn(sid, "Search the web for Python release notes")
    sent_tools = [t.name for t in transport.calls[0]["tools"]]
    assert "web_search" not in sent_tools
    assert "Websearch Safety Policy: OFF" in transport.calls[0]["system"]
    store.close()


# ---------------------------------------------------------------------------
# 4. Config Persistence, Runtime Integration & Dashboard API / UI
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_config_and_runtime_wire_websearch_policy(tmp_path: Path, anthropic_key_env) -> None:
    cfg = HermclawConfig.model_validate({
        "brain": {
            "model": {
                "provider": "anthropic",
                "model_name": "claude-sonnet-4-6",
                "api_key_env": "ANTHROPIC_API_KEY",
            }
        },
        "tools": {
            "websearch": {
                "mode": "selected",
                "allowed_domains": ["https://docs.python.org/3/", "wikipedia.org"],
                "blocked_domains": ["spam.example"],
                "enforce_on_fetch": True,
            }
        },
    })
    rt = await build_agent_runtime("default", cfg, ProfileManager(home=tmp_path))
    try:
        assert rt.web_policy is not None
        assert rt.web_policy.mode == "selected"
        assert rt.web_policy.allowed_domains == ["docs.python.org", "wikipedia.org"]
        assert rt.tool_dispatcher.web_policy is rt.web_policy
    finally:
        await rt.aclose()


def test_dashboard_websearch_api_roundtrip_and_ui(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)  # seed default config

    fake_policy = WebSearchPolicy(mode="on")
    fake_runtime = SimpleNamespace(
        paths=SimpleNamespace(root=tmp_path / "profiles" / "default"),
        web_policy=fake_policy,
        tool_dispatcher=ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), web_policy=fake_policy),
        agent=SimpleNamespace(),
    )
    svc = DashboardService(config_path=cfg_path)
    svc._runtime = fake_runtime

    app = create_dashboard_app(config_path=cfg_path, service=svc)
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    # 1. Dashboard UI markup and JS include all 4 options + handlers
    html = client.get("/").text
    assert 'id="card-websearch-settings"' in html
    assert 'id="websearch-mode-select"' in html
    assert 'data-mode="off"' in html
    assert 'data-mode="on"' in html
    assert 'data-mode="safe"' in html
    assert 'data-mode="selected"' in html
    assert 'id="websearch-selected-panel"' in html

    js = client.get("/static/js/dashboard.js").text
    assert "loadWebsearchSettings" in js
    assert "saveWebsearchSettings" in js
    assert "setupWebsearchHandlers" in js
    assert "setupCommandPalette" in js
    assert "setupSidebarRailToggle" in js

    css = client.get("/static/css/dashboard.css").text
    assert "--cyber-yellow: #fcee0a" in css
    assert "cyberdeck-theme" in html
    assert 'id="cmd-palette-overlay"' in html
    assert 'id="btn-toggle-sidebar"' in html
    assert 'id="topbar-websearch-pill"' in html

    # 2. GET initial settings
    get_res = client.get("/api/settings/websearch")
    assert get_res.status_code == 200
    assert get_res.json()["mode"] == "on"
    assert len(get_res.json()["safe_domains"]) >= 20

    # 3. POST selected mode normalizes URLs, persists YAML, and hot-updates runtime
    post_res = client.post("/api/settings/websearch", json={
        "mode": "selected",
        "allowed_domains": ["https://docs.python.org/3/", "github.com"],
        "blocked_domains": ["evil.example"],
        "enforce_on_fetch": True,
    })
    assert post_res.status_code == 200, post_res.text
    body = post_res.json()
    assert body["mode"] == "selected"
    assert body["allowed_domains"] == ["docs.python.org", "github.com"]
    assert body["blocked_domains"] == ["evil.example"]
    assert fake_policy.mode == "selected"
    assert fake_policy.allowed_domains == ["docs.python.org", "github.com"]

    reloaded = load_config(cfg_path)
    assert reloaded.valid
    assert reloaded.config.tools.websearch.mode == "selected"
    assert reloaded.config.tools.websearch.allowed_domains == ["docs.python.org", "github.com"]

    # 4. Test URL simulator endpoint
    test_allow = client.post("/api/settings/websearch/test", json={"url": "https://docs.python.org/3/library/"})
    assert test_allow.status_code == 200 and test_allow.json()["allowed"] is True

    test_deny = client.post("/api/settings/websearch/test", json={"url": "https://reddit.com/r/python"})
    assert test_deny.status_code == 200 and test_deny.json()["allowed"] is False

    # 5. Switch to safe & off modes cleanly
    safe_res = client.post("/api/settings/websearch", json={"mode": "safe"})
    assert safe_res.status_code == 200 and safe_res.json()["mode"] == "safe"
    assert fake_policy.mode == "safe"

    off_res = client.post("/api/settings/websearch", json={"mode": "off"})
    assert off_res.status_code == 200 and off_res.json()["mode"] == "off"
    assert fake_policy.mode == "off"

    # 6. Validation errors return HTTP 400
    bad_mode = client.post("/api/settings/websearch", json={"mode": "bogus"})
    assert bad_mode.status_code == 400
    bad_dom = client.post("/api/settings/websearch", json={"mode": "selected", "allowed_domains": ["127.0.0.1"]})
    assert bad_dom.status_code == 400
