"""Tests for Token Usage, USD Cost Estimation, Latency Telemetry, Tool Cache Hit Rate, CLI & Dashboard API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hermclaw.brain.agent_loop import HermclawAgent
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.model_catalog import CostTracker, ModelCatalog
from hermclaw.brain.profiles import IdentityFiles, ProfileManager
from hermclaw.brain.transports.base import AgentResponse, ToolCallRequest, Usage
from hermclaw.brain.transports.fake import FakeTransport
from hermclaw.cli import app as cli_app
from hermclaw.config import ModelConfig
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolABC, ToolDispatcher, ToolResult, ToolSpec


def test_model_catalog_cost_estimation_and_tracker():
    cat = ModelCatalog()
    # gpt-4o: $2.50/1M in, $10.00/1M out
    cost = cat.estimate_cost_usd("gpt-4o", input_tokens=1_000_000, output_tokens=500_000)
    assert cost == pytest.approx(2.50 + 5.00)
    assert cat.estimate_cost_usd("gemma4:12b", input_tokens=10_000, output_tokens=2_000) == 0.0

    tracker = CostTracker()
    entry = tracker.record("gpt-4o", 200_000, 100_000, cat)
    assert entry.cost_usd == pytest.approx(0.50 + 1.00)
    assert tracker.total_tokens == 300_000


def test_memory_store_telemetry_summary(tmp_path: Path):
    store = MemoryStore(tmp_path / "state.db")
    s1 = store.create_session(channel="cli", model="gpt-4o")
    store.record_turn_telemetry(
        session_id=s1,
        model="gpt-4o",
        provider="openai_compat",
        input_tokens=2000,
        output_tokens=1000,
        cost_usd=0.015,
        latency_ms=420.0,
        tool_calls_count=4,
        tool_cache_hits=2,
        stop_reason="end_turn",
    )
    store.record_turn_telemetry(
        session_id=s1,
        model="gemma4:12b",
        provider="openai_compat",
        input_tokens=500,
        output_tokens=200,
        cost_usd=0.0,
        latency_ms=180.0,
        tool_calls_count=2,
        tool_cache_hits=0,
        stop_reason="end_turn",
    )

    summary = store.get_telemetry_summary(days=30)
    assert summary["total_turns"] == 2
    assert summary["total_sessions"] == 1
    assert summary["total_tokens"] == 3700
    assert summary["total_cost_usd"] == pytest.approx(0.015)
    assert summary["avg_latency_ms"] == pytest.approx(300.0)
    assert summary["total_tool_calls"] == 6
    assert summary["total_tool_cache_hits"] == 2
    assert summary["tool_cache_hit_rate"] == pytest.approx(33.3, abs=0.1)
    assert len(summary["by_model"]) == 2
    assert len(summary["daily"]) == 1
    store.close()


@pytest.mark.asyncio
async def test_agent_loop_records_cost_latency_and_cache_hits(tmp_path: Path):
    paths = ProfileManager(tmp_path).ensure_profile("default")
    store = MemoryStore(paths.state_db)
    sid = await store.a_create_session(channel="cli", model="gpt-4o")

    dispatcher = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))

    class _RoTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="file_read",
                description="read",
                parameters={"type": "object", "properties": {"path": {"type": "string"}}},
                read_only=True,
            )

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            return ToolResult(ok=True, output="hello")

    dispatcher.register(_RoTool())

    transport = FakeTransport([
        AgentResponse(
            text="",
            tool_calls=[
                ToolCallRequest(id="1", name="file_read", arguments={"path": "a.txt"}),
                ToolCallRequest(id="2", name="file_read", arguments={"path": "a.txt"}),  # cached/deduped
            ],
            stop_reason="tool_use",
            usage=Usage(input_tokens=600, output_tokens=200),
        ),
        AgentResponse(
            text="All read!",
            tool_calls=[],
            stop_reason="end_turn",
            usage=Usage(input_tokens=400, output_tokens=300),
        ),
    ])

    agent = HermclawAgent(
        profile="default",
        memory_store=store,
        identity_files=IdentityFiles(paths),
        skill_registry=SkillRegistry(paths.skills_dir),
        tool_dispatcher=dispatcher,
        transport=transport,
        model_config=ModelConfig(provider="openai_compat", model_name="gpt-4o"),
    )

    turn = await agent.run_turn(sid, "Read a.txt twice")
    # 1000 in @ $2.50/1M = $0.0025; 500 out @ $10.00/1M = $0.0050 -> $0.0075
    assert turn.cost_usd == pytest.approx(0.0075)
    assert turn.latency_ms >= 0.0

    sess = await store.a_get_session(sid)
    assert sess is not None
    assert sess.token_count == 1500
    assert sess.cost_usd == pytest.approx(0.0075)

    tel = await store.a_get_telemetry_summary(days=7)
    assert tel["total_turns"] == 1
    assert tel["total_tool_calls"] == 2
    assert tel["total_tool_cache_hits"] == 1
    assert tel["by_model"][0]["model"] == "gpt-4o"
    store.close()


def test_telemetry_cli_and_dashboard_api(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path))
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)

    paths = ProfileManager(tmp_path).ensure_profile("default")
    store = MemoryStore(paths.state_db)
    sid = store.create_session(channel="web", model="gpt-4o")
    store.record_turn_telemetry(
        session_id=sid,
        model="gpt-4o",
        provider="openai_compat",
        input_tokens=4000,
        output_tokens=1000,
        cost_usd=0.02,
        latency_ms=250.0,
        tool_calls_count=3,
        tool_cache_hits=1,
    )
    store.close()

    # 1. CLI `hermclaw --json telemetry`
    res_cli = CliRunner().invoke(cli_app, ["--json", "telemetry", "--days", "14"])
    assert res_cli.exit_code == 0, res_cli.output
    cli_data = json.loads(res_cli.output)
    assert cli_data["total_turns"] == 1
    assert cli_data["total_tokens"] == 5000
    assert cli_data["total_cost_usd"] == pytest.approx(0.02)

    # 2. Dashboard /api/telemetry + / HTML markup
    app = create_dashboard_app(service=DashboardService())
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})
    api_res = client.get("/api/telemetry?days=30")
    assert api_res.status_code == 200
    assert api_res.json()["total_tokens"] == 5000
    assert api_res.json()["by_model"][0]["model"] == "gpt-4o"

    html = client.get("/").text
    assert "tel-total-cost" in html
    assert "tel-cache-hit-rate" in html


def test_system_gpu_metrics_and_ui_wiring(monkeypatch, tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from hermclaw.tools.system_info import query_gpu_metrics

    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)

    # 1. Missing nvidia-smi gracefully reports unavailable
    with patch("hermclaw.tools.system_info.shutil.which", return_value=None):
        no_gpu = query_gpu_metrics()
        assert no_gpu["gpu_available"] is False
        assert no_gpu["gpu_percent"] is None

    # 2. Live NVIDIA output parsed cleanly & fallback when utilization is [N/A]
    fake_ok = SimpleNamespace(
        returncode=0,
        stdout="NVIDIA GeForce RTX 4060 Laptop GPU, 37, 2048, 8188, 54\n",
    )
    with patch("hermclaw.tools.system_info.shutil.which", return_value="nvidia-smi"):
        with patch("hermclaw.tools.system_info.subprocess.run", return_value=fake_ok):
            gpu = query_gpu_metrics()
            assert gpu["gpu_available"] is True
            assert gpu["gpu_name"] == "NVIDIA GeForce RTX 4060 Laptop GPU"
            assert gpu["gpu_percent"] == 37.0
            assert gpu["gpu_mem_used_mb"] == 2048.0
            assert gpu["gpu_mem_total_mb"] == 8188.0
            assert gpu["gpu_temp_c"] == 54.0

        fake_na = SimpleNamespace(returncode=0, stdout="NVIDIA Test GPU, [N/A], 1024, 4096, [N/A]\n")
        with patch("hermclaw.tools.system_info.subprocess.run", return_value=fake_na):
            gpu_na = query_gpu_metrics()
            assert gpu_na["gpu_available"] is True
            assert gpu_na["gpu_percent"] == 25.0
            assert gpu_na["gpu_temp_c"] is None

    # 3. /api/system & UI include GPU telemetry alongside CPU/RAM
    app = create_dashboard_app(service=DashboardService())
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})
    with patch("hermclaw.tools.system_info.shutil.which", return_value="nvidia-smi"), patch(
        "hermclaw.tools.system_info.subprocess.run", return_value=fake_ok
    ):
        sys_res = client.get("/api/system")
        assert sys_res.status_code == 200
        payload = sys_res.json()
        assert "cpu_percent" in payload and "ram_percent" in payload
        assert payload["gpu_available"] is True
        assert payload["gpu_percent"] == 37.0

    html = client.get("/").text
    assert 'id="quick-gpu-meter"' in html
    assert 'id="quick-gpu-text"' in html
    assert 'id="quick-gpu-bar"' in html
    assert 'id="overview-gpu-summary"' in html

    js = client.get("/static/js/dashboard.js").text
    assert "quick-gpu-text" in js
    assert "overview-gpu-summary" in js
