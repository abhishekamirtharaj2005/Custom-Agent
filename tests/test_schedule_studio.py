"""Tests for Automations & Schedule Studio (Cron UI, Heartbeat, Run Now, & Quick Timers)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from hermclaw.config import load_config
from hermclaw.dashboard.schedule_studio import validate_and_describe_cron
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.tools.scheduler_tool import ScheduleDB


def test_cron_validation_and_human_description() -> None:
    res = validate_and_describe_cron("0 9 * * *", next_count=3)
    assert res["valid"] is True
    assert res["description"] == "Every day at 09:00"
    assert len(res["next_runs"]) == 3

    try:
        validate_and_describe_cron("not a cron")
        assert False, "Expected ValueError on invalid cron"
    except ValueError:
        pass


def test_dashboard_schedule_studio_crud_timers_and_run_now(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()

    # Seed one quick timer in schedules.db
    db = ScheduleDB(tmp_path / "schedules.db")
    tmr_id = db.create("Stretch break", "interval", "30m", "Stand up and stretch")
    db.close()

    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {token}"})

        # 1. Overview & live cron preview
        ov = client.get("/api/schedules")
        assert ov.status_code == 200
        assert len(ov.json()["templates"]) >= 3
        assert len(ov.json()["quick_timers"]) == 1

        ok_prev = client.post("/api/schedules/validate-cron", json={"cron": "0 18 * * 1-5"})
        assert ok_prev.status_code == 200
        assert "weekday" in ok_prev.json()["description"].lower()

        assert client.post("/api/schedules/validate-cron", json={"cron": "bad cron"}).status_code == 400

        # 2. Update heartbeat (validates duration!)
        assert client.post("/api/schedules/heartbeat", json={"every": "0s"}).status_code == 400
        hb_ok = client.post(
            "/api/schedules/heartbeat",
            json={"enabled": True, "every": "15m", "show_ok": True, "show_alerts": True},
        )
        assert hb_ok.status_code == 200
        assert hb_ok.json()["heartbeat"]["every"] == "15m"
        assert hb_ok.json()["heartbeat"]["show_ok"] is True

        # 3. Create & update cron job in hermclaw.yaml
        add_res = client.post(
            "/api/schedules/jobs",
            json={
                "id": "Morning Brief",
                "cron": "0 9 * * *",
                "prompt": "Summarize today's open tasks and budget.",
            },
        )
        assert add_res.status_code == 200
        jobs = add_res.json()["jobs"]
        assert len(jobs) == 1
        assert jobs[0]["id"] == "morning-brief"
        assert jobs[0]["description"] == "Every day at 09:00"

        reloaded = load_config(cfg_path).config
        assert reloaded is not None and len(reloaded.body.scheduler.jobs) == 1
        assert reloaded.body.scheduler.jobs[0].id == "morning-brief"

        # 4. Run automation immediately with mocked runtime
        class _FakeStore:
            async def a_create_session(self, channel: str, model: str) -> str:
                return "sess_sched_1"

        class _FakeAgent:
            memory_store = _FakeStore()
            model_config = SimpleNamespace(model_name="fake-model")

            async def run_turn(self, session_id: str, prompt: str, execution_context=None):
                return SimpleNamespace(text="All systems normal. 2 tasks due today.")

        svc._runtime = SimpleNamespace(
            agent=_FakeAgent(),
            paths=SimpleNamespace(workspace_dir=tmp_path),
        )
        run_res = client.post("/api/schedules/jobs/morning-brief/run")
        assert run_res.status_code == 200
        assert "2 tasks due today" in run_res.json()["output"]

        ov_after = client.get("/api/schedules").json()
        assert len(ov_after["history"]) == 1
        assert ov_after["history"][0]["job_id"] == "morning-brief"

        # 5. Pause / resume / cancel quick timer
        assert client.post(f"/api/schedules/timers/{tmr_id}/pause").status_code == 200
        assert client.post(f"/api/schedules/timers/{tmr_id}/resume").status_code == 200
        can_res = client.post(f"/api/schedules/timers/{tmr_id}/cancel")
        assert can_res.status_code == 200
        assert can_res.json()["quick_timers"][0]["status"] == "cancelled"

        # 6. Delete cron job
        del_res = client.delete("/api/schedules/jobs/morning-brief")
        assert del_res.status_code == 200
        assert del_res.json()["jobs"] == []
        assert client.delete("/api/schedules/jobs/missing").status_code == 404
