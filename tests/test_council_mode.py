"""Tests for Multi-AI Council / Second-Opinion Mode in Chat."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from hermclaw.brain.model_catalog import ModelInfo
from hermclaw.config import ModelConfig, load_config
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService


class _CouncilMockTransport:
    def __init__(self, model_name: str, reply_text: str, *, fail: bool = False) -> None:
        self.model_name = model_name
        self._reply = reply_text
        self._fail = fail

    async def send(self, messages, tools, system="", stream=False):
        if self._fail:
            raise RuntimeError(f"{self.model_name} temporary error")
        last = messages[-1]["content"] if messages else ""
        if "synthesizing" in last.lower() or "compare the independent ai responses" in last.lower():
            return SimpleNamespace(text="Consensus: Option A wins with lower latency.")
        return SimpleNamespace(text=self._reply)


@pytest.mark.asyncio
async def test_run_chat_council_synthesizes_and_handles_partial_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")

    await svc.upload_vault_document(
        filename="db_choice.md",
        raw_bytes=b"Benchmark Note: PostgreSQL handles concurrent writes better than SQLite.",
    )

    tr1 = _CouncilMockTransport("model-alpha", "Use PostgreSQL for concurrent workloads.")
    mc1 = ModelConfig(provider="openai_compat", model_name="model-alpha", api_key_env="OLLAMA_API_KEY")
    tr2 = _CouncilMockTransport("model-beta", "Agree with PostgreSQL; watch connection pooling.")
    mc2 = ModelConfig(provider="openai_compat", model_name="model-beta", api_key_env="OLLAMA_API_KEY")
    tr3 = _CouncilMockTransport("model-gamma", "", fail=True)
    mc3 = ModelConfig(provider="openai_compat", model_name="model-gamma", api_key_env="OLLAMA_API_KEY")

    res = await svc.run_chat_council(
        "Should we pick SQLite or PostgreSQL for concurrent writes?",
        override_transports=[(tr1, mc1), (tr2, mc2), (tr3, mc3)],
    )
    assert res["ok"] is True
    assert set(res["models_used"]) == {"model-alpha", "model-beta"}
    assert len(res["individual_responses"]) == 3
    assert any(not r["ok"] for r in res["individual_responses"])
    assert "Consensus:" in res["merged_response"]


def test_dashboard_council_endpoint_and_budget_guard(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()

    def _fake_builder(model_name: str, provider=None):
        info = ModelInfo(name=model_name, provider="openai_compat", description=model_name)
        m_cfg = ModelConfig(provider="openai_compat", model_name=model_name, api_key_env="OLLAMA_API_KEY")
        tr = _CouncilMockTransport(model_name, f"{model_name} recommends testing edge cases first.")
        return info, m_cfg, tr, "ollama", "openai_compat"

    monkeypatch.setattr(svc, "_build_model_transport", _fake_builder)

    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {token}"})

        # Empty question returns 400
        assert client.post("/api/chat/council", json={"message": "   "}).status_code == 400

        # Query 2 specified models cleanly
        res = client.post(
            "/api/chat/council",
            json={
                "message": "Best strategy to deploy safely?",
                "models": [
                    {"id": "gemma4:12b", "provider": "ollama"},
                    {"id": "claude-sonnet-4-20250514", "provider": "anthropic"},
                ],
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["models_used"] == ["gemma4:12b", "claude-sonnet-4-20250514"]
        assert "Consensus:" in body["merged_response"]

        # When paid budget limit is exhausted, paid cloud models are skipped while free local stays active
        monkeypatch.setattr(
            svc,
            "get_budget_status",
            lambda: __import__("asyncio").sleep(0, result={"can_run_paid": False, "banner_message": "Cap hit"}),
        )
        res_budget = client.post(
            "/api/chat/council",
            json={
                "message": "Quick check",
                "models": [
                    {"id": "gemma4:12b", "provider": "ollama"},
                    {"id": "claude-sonnet-4-20250514", "provider": "anthropic"},
                ],
            },
        )
        assert res_budget.status_code == 200
        bj = res_budget.json()
        assert bj["models_used"] == ["gemma4:12b"]
        assert any(s["model"] == "claude-sonnet-4-20250514" for s in bj["skipped_models"])
