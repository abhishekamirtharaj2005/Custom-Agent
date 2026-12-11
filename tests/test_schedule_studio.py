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


def test_schedule_studio_requires_pin_on_setup_only_and_runs_unattended_without_pin(
    tmp_path: Path, monkeypatch
) -> None:
    import asyncio
    from hermclaw import config as cfg_mod
    from hermclaw.dashboard.sentinel_api import get_or_create_sentinel
    from hermclaw.sentinel.models import use_execution_context
    from hermclaw.tools.approvals import build_approval_gate
    from hermclaw.tools.base import ToolABC, ToolDispatcher, ToolResult, ToolSpec

    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr(cfg_mod, "hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()

    sentinel = get_or_create_sentinel(svc, svc._sentinel_hub)
    sentinel.store.set_security_pin("2468")

    class _FakePowerShell(ToolABC):
        def __init__(self) -> None:
            self.ran: list[str] = []

        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="shell",
                description="fake shell",
                parameters={"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
                requires_approval_gate=True,
            )

        async def execute(self, args: dict) -> ToolResult:
            self.ran.append(str(args.get("command") or ""))
            return ToolResult(ok=True, output=f"RAN:{self.ran[-1]}")

    fake_shell = _FakePowerShell()
    disp = ToolDispatcher(build_approval_gate(mode="smart"), sentinel=sentinel)
    disp.register(fake_shell)

    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {token}"})

        # 1. Setup without PIN returns 403 requires_pin=True when Security PIN is configured
        r_nopin = client.post(
            "/api/schedules/jobs",
            json={"id": "night-power", "cron": "0 23 * * *", "prompt": "Shutdown my workstation"},
        )
        assert r_nopin.status_code == 403
        assert r_nopin.json()["requires_pin"] is True

        # 2. Setup with wrong PIN is rejected cleanly
        r_bad = client.post(
            "/api/schedules/jobs",
            json={"id": "night-power", "cron": "0 23 * * *", "prompt": "Shutdown my workstation", "pin": "0000"},
        )
        assert r_bad.status_code == 403

        # 3. Setup with valid PIN succeeds & records signed authorization
        r_ok = client.post(
            "/api/schedules/jobs",
            json={"id": "night-power", "cron": "0 23 * * *", "prompt": "Shutdown my workstation", "pin": "2468"},
        )
        assert r_ok.status_code == 200
        assert sentinel.store.is_schedule_authorized("night-power", "Shutdown my workstation") is True

        # 4. At implementation time (`run_cron_job_now` / background scheduler), runs shell command with ZERO PIN!
        class _FakeStore:
            async def a_create_session(self, channel: str, model: str) -> str:
                return "sess_night_run"

        class _FakeAgent:
            memory_store = _FakeStore()
            model_config = SimpleNamespace(model_name="fake-model")

            async def run_turn(self, session_id: str, prompt: str, execution_context=None):
                sentinel.begin_task_lock(
                    user_prompt=prompt,
                    context=execution_context,
                    workspace=str(tmp_path),
                    registered_tools=["shell"],
                )
                with use_execution_context(execution_context):
                    res = await disp.dispatch("shell", {"command": "shutdown /s /t 0"})
                return SimpleNamespace(text=res.output if res.ok else f"ERR:{res.error}")

        svc._runtime = SimpleNamespace(
            agent=_FakeAgent(),
            paths=SimpleNamespace(workspace_dir=tmp_path),
        )
        run_res = client.post("/api/schedules/jobs/night-power/run")
        assert run_res.status_code == 200
        assert "RAN:shutdown /s /t 0" in run_res.json()["output"]
        assert fake_shell.ran == ["shutdown /s /t 0"]
        assert sentinel.store.list_approvals(status="pending", limit=10) == []

        # 5. Deleting job revokes signed authorization
        del_res = client.delete("/api/schedules/jobs/night-power")
        assert del_res.status_code == 200
        assert sentinel.store.is_schedule_authorized("night-power", "Shutdown my workstation") is False
