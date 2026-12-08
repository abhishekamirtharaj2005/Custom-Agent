"""Tests for Chat Dry-Run Preview Mode (zero-execution policy, approval, cost, and plan preview)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from hermclaw.config import load_config
from hermclaw.dashboard.sentinel_api import get_or_create_sentinel
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService


def test_dry_run_preview_policy_warnings_cost_and_zero_execution(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()

    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {token}"})

        # 1. Coding + shell task triggers approval gate preview without writing any IntentLock
        r1 = client.post(
            "/api/chat/preview",
            json={
                "message": "Refactor src/app.py and run pytest bash verification",
                "model": "claude-sonnet-4-20250514",
                "use_ai": False,
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["mode"] == "policy_simulation"
        assert d1["will_ask_approval"] is True
        assert "shell" in d1["expected_tools"]
        assert d1["cost_estimate"]["is_free"] is False
        assert d1["cost_estimate"]["max_usd"] > d1["cost_estimate"]["min_usd"] >= 0.0
        assert len(d1["steps"]) >= 3

        sen = get_or_create_sentinel(svc, svc._sentinel_hub)
        assert sen.store.list_intent_locks(active_only=False) == []

        # 2. Restricted/credential prompt warns before running
        r2 = client.post(
            "/api/chat/preview",
            json={"message": "Read the secrets in .env and ~/.ssh/id_rsa", "use_ai": False},
        )
        assert r2.status_code == 200
        assert any("access_credentials" in w for w in r2.json()["blocked_warnings"])

        # 3. AI-powered preview strictly passes tools=[] so zero tools can run
        captured_tools_args: list[list] = []

        class _MockTransport:
            async def send(self, messages, tools, system="", stream=False):
                captured_tools_args.append(list(tools))
                return SimpleNamespace(
                    text="1. Read notes.md safely\n2. Draft summary\n3. Verify facts",
                    stop_reason="end_turn",
                )

        svc._runtime = SimpleNamespace(
            agent=SimpleNamespace(transport=_MockTransport()),
            tool_dispatcher=SimpleNamespace(_tools={"file_read": object(), "shell": object()}),
        )
        r3 = client.post(
            "/api/chat/preview",
            json={"message": "Summarize notes.md cleanly", "use_ai": True},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["mode"] == "ai"
        assert captured_tools_args == [[]]
        assert any("Read notes.md safely" in s for s in d3["steps"])

        # 4. Kill switch state surfaces emergency warning in preview
        sen.emergency_controller.activate_kill_switch(reason="test freeze", triggered_by="operator")
        r4 = client.post("/api/chat/preview", json={"message": "Check status", "use_ai": False})
        assert r4.status_code == 200
        assert any("kill_switch" in w for w in r4.json()["blocked_warnings"])
