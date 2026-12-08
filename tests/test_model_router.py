"""Tests for Complexity-Aware Semantic Model Auto-Router, Escalation Cascade, and Dashboard Routing API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hermclaw.brain.agent_loop import FallbackEntry, HermclawAgent
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.model_router import (
    SmartModelRouter,
    classify_prompt_complexity,
    score_model_capability,
)
from hermclaw.brain.profiles import IdentityFiles, ProfileManager
from hermclaw.brain.transports.base import AgentResponse, Usage
from hermclaw.brain.transports.fake import FakeTransport
from hermclaw.config import ModelConfig
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher


def test_classify_prompt_complexity_tiers():
    fast = classify_prompt_complexity("hi", tools_count=4)
    assert fast.tier == "fast"
    assert fast.score < 0.35

    balanced = classify_prompt_complexity(
        "Please summarize recent session logs and list open issues in a clean table.",
        tools_count=6,
    )
    assert balanced.tier == "balanced"
    assert 0.35 <= balanced.score < 0.68

    frontier = classify_prompt_complexity(
        "Refactor async SQLite concurrency race condition and debug this Traceback (most recent call last):\n"
        "```python\ndef run():\n  pass\n```",
        tools_count=16,
        context_tokens=18_000,
        message_count=14,
    )
    assert frontier.tier == "frontier"
    assert frontier.score >= 0.68


def test_score_model_capability_and_candidate_ordering():
    rank_local, _ = score_model_capability("gemma4:12b")
    rank_mini, cost_mini = score_model_capability("gpt-4o-mini")
    rank_pro, cost_pro = score_model_capability("gpt-4o")

    assert rank_local == 0
    assert rank_mini == 1 and cost_mini > 0
    assert rank_pro == 2 and cost_pro > cost_mini

    frontier_pair = ("tr_pro", ModelConfig(provider="openai_compat", model_name="gpt-4o"))
    balanced_pair = ("tr_mini", ModelConfig(provider="openai_compat", model_name="gpt-4o-mini"))
    fast_pair = ("tr_local", ModelConfig(provider="openai_compat", model_name="gemma4:12b"))
    candidates = [frontier_pair, balanced_pair, fast_pair]

    router_auto = SmartModelRouter(mode="auto")
    ordered_fast, a1 = router_auto.select_candidates(candidates, user_message="hello")
    assert a1.tier == "fast"
    assert ordered_fast[0][1].model_name == "gemma4:12b"

    ordered_frontier, a2 = router_auto.select_candidates(
        candidates,
        user_message="refactor async concurrency race condition and debug Traceback:\n```python\ndef x(): pass\n```",
        tools_count=16,
        context_tokens=18_000,
    )
    assert a2.tier == "frontier"
    assert ordered_frontier[0][1].model_name == "gpt-4o"

    router_saver = SmartModelRouter(mode="cost_saver")
    ordered_saver, _ = router_saver.select_candidates(
        candidates,
        user_message="architect distributed consensus algorithm refactor security audit",
        tools_count=16,
    )
    assert ordered_saver[0][1].model_name == "gemma4:12b"

    router_off = SmartModelRouter(mode="off")
    ordered_off, _ = router_off.select_candidates(candidates, user_message="hello")
    assert ordered_off[0][1].model_name == "gpt-4o"


@pytest.mark.asyncio
async def test_agent_loop_auto_routes_and_escalates_on_weak_response(tmp_path: Path):
    paths = ProfileManager(tmp_path).ensure_profile("default")
    store = MemoryStore(paths.state_db)
    sid = await store.a_create_session(channel="cli", model="gpt-4o")

    # Configure primary = gpt-4o, fallback 1 = gpt-4o-mini, fallback 2 = gemma4:12b
    tr_frontier = FakeTransport([
        AgentResponse(
            text="Solved accurately with full code.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=Usage(input_tokens=120, output_tokens=60),
        )
    ])
    tr_fast = FakeTransport([
        AgentResponse(
            text="As an AI assistant, I cannot perform that action.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=Usage(input_tokens=40, output_tokens=15),
        )
    ])

    dispatcher = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    agent = HermclawAgent(
        profile="default",
        memory_store=store,
        identity_files=IdentityFiles(paths),
        skill_registry=SkillRegistry(paths.skills_dir),
        tool_dispatcher=dispatcher,
        transport=tr_frontier,
        model_config=ModelConfig(provider="openai_compat", model_name="gpt-4o"),
        fallbacks=[
            FallbackEntry(
                transport=tr_fast,
                model_config=ModelConfig(provider="openai_compat", model_name="gemma4:12b"),
            )
        ],
    )
    agent.model_router.set_mode("auto")

    # Simple prompt routes to fast gemma4:12b first -> weak refusal triggers escalation to gpt-4o!
    turn = await agent.run_turn(sid, "hi")
    assert turn.text == "Solved accurately with full code."
    assert turn.routed_tier == "fast"
    assert agent.model_router.escalations == 1
    assert tr_fast.calls and len(tr_fast.calls) == 1
    assert tr_frontier.calls and len(tr_frontier.calls) == 1
    # Accumulated usage includes both escalated + final response tokens (160 in, 75 out)
    sess = await store.a_get_session(sid)
    assert sess is not None
    assert sess.token_count == 235
    store.close()


def test_dashboard_routing_api_and_ui_controls(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_AUTO_ROUTE", raising=False)

    app = create_dashboard_app(service=DashboardService())
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    g1 = client.get("/api/routing")
    assert g1.status_code == 200
    assert g1.json()["mode"] == "off"

    p1 = client.post("/api/routing", json={"mode": "cost_saver"})
    assert p1.status_code == 200
    assert p1.json()["mode"] == "cost_saver"

    bad = client.post("/api/routing", json={"mode": "unknown_mode"})
    assert bad.status_code == 400

    cls_res = client.post("/api/routing/classify", json={
        "prompt": "Refactor async race condition and debug Traceback ```def f(): pass```",
        "tools_count": 15,
    })
    assert cls_res.status_code == 200
    assert cls_res.json()["tier"] == "frontier"

    html = client.get("/").text
    assert 'id="routing-mode-select"' in html
    js = client.get("/static/js/dashboard.js").text
    assert js.count("Semantic Auto-Router") == 1
