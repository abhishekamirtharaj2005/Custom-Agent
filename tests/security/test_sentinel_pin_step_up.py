"""Tests for SENTINEL Security PIN step-up authentication across Gateway, Dashboard, Channels, and Alerts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from hermclaw.body.channels.base import IncomingMessage, OutgoingMessage
from hermclaw.config import HermclawConfig, ModelConfig, ToolsApprovalsConfig, ToolsConfig, load_config
from hermclaw.dashboard.sentinel_api import get_or_create_sentinel
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.sentinel.alerts import AlertSettings
from hermclaw.sentinel.gateway import SentinelGateway
from hermclaw.sentinel.models import ExecutionContext, GatewayDecision, TrustLevel, use_execution_context
from hermclaw.sentinel.pin_auth import (
    PinAttemptTracker,
    hash_pin,
    inspect_pin_protected_action,
    validate_pin_format,
    verify_pin_hash,
)
from hermclaw.sentinel.store import SentinelStore
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolABC, ToolDispatcher, ToolResult, ToolSpec


def test_pin_auth_patterns_hashing_and_lockout(tmp_path: Path) -> None:
    for cmd in (
        "shutdown /s /t 0",
        "shutdown -h now",
        "powershell -Command Stop-Computer",
        "Restart-Computer -Force",
        "systemctl poweroff",
        "taskkill /f /im explorer.exe",
        "Stop-Process -Name chrome -Force",
        "chmod 777 /var/www/html",
        "rm -rf ./temp_build",
        "DROP TABLE users;",
    ):
        req, tags, reason = inspect_pin_protected_action("shell", {"command": cmd}, cmd)
        assert req is True, f"Expected PIN protection for: {cmd}"
        assert tags
        assert "PIN" in reason

    for safe_cmd in ("echo hello", "git status", "pytest -q", "dir", "ls -la"):
        req, tags, _ = inspect_pin_protected_action("shell", {"command": safe_cmd}, safe_cmd)
        assert req is False
        assert tags == []

    # Process tool termination also flagged
    req_proc, tags_proc, _ = inspect_pin_protected_action("process", {"action": "kill", "pid": 123}, "kill")
    assert req_proc is True
    assert "process_kill:process_tool" in tags_proc

    # Format validation & PBKDF2 hash/verify
    assert validate_pin_format(" 2468 ") == "2468"
    with pytest.raises(ValueError):
        validate_pin_format("12")
    with pytest.raises(ValueError):
        validate_pin_format("12 34")

    encoded = hash_pin("2468")
    assert encoded.startswith("pbkdf2_sha256$")
    assert "2468" not in encoded
    assert verify_pin_hash("2468", encoded) is True
    assert verify_pin_hash("9999", encoded) is False

    # Brute-force lockout after 5 wrong failures
    tracker = PinAttemptTracker(max_attempts=5, lockout_seconds=60.0)
    for idx in range(4):
        rem, lock_s = tracker.record_failure("op1")
        assert rem == 4 - idx
        assert lock_s == 0
    rem5, lock_s5 = tracker.record_failure("op1")
    assert rem5 == 0 and lock_s5 > 0
    locked, wait_s = tracker.check_locked("op1")
    assert locked is True and wait_s > 0
    tracker.reset("op1")
    assert tracker.check_locked("op1")[0] is False

    # SentinelStore persistence + set/verify/clear
    store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    try:
        assert store.has_security_pin() is False
        assert store.is_pin_required_for_critical() is True
        store.set_security_pin("4321")
        assert store.has_security_pin() is True
        assert store.verify_security_pin("4321") is True
        assert store.verify_security_pin("0000") is False
        store.clear_security_pin()
        assert store.has_security_pin() is False
    finally:
        store.close()


class _FakeShellTool(ToolABC):
    def __init__(self) -> None:
        self.executed: list[str] = []

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="shell",
            description="fake shell",
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
            requires_approval_gate=True,
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        cmd = str(args.get("command") or "")
        self.executed.append(cmd)
        return ToolResult(ok=True, output=f"EXECUTED:{cmd}")


@pytest.mark.asyncio
async def test_gateway_shutdown_asks_pin_even_in_off_mode_and_hardline_stays_blocked(tmp_path: Path) -> None:
    store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    gw = SentinelGateway(store=store, approval_gate_mode="off", approval_timeout_seconds=5.0)
    gw.event_listener = lambda _ev: None
    store.set_security_pin("2468")

    fake_shell = _FakeShellTool()
    dispatcher = ToolDispatcher(
        approval_gate=ApprovalGate(ApprovalsConfig(mode="off")),
        sentinel=gw,
    )
    dispatcher.register(fake_shell)

    ctx = ExecutionContext(
        principal_id="owner:local",
        agent_id="primary",
        task_id="tsk_shutdown_1",
        channel="web-dashboard",
        source_trust=TrustLevel.USER_AUTHORIZED,
        interactive_approver=True,
    )
    gw.begin_task_lock(
        user_prompt="run shutdown /s /t 0",
        context=ctx,
        workspace=str(tmp_path),
        registered_tools=["shell"],
    )

    try:
        # 1. Hardline catastrophic command stays hard-blocked (NEVER bypassable by PIN)
        with use_execution_context(ctx):
            hard_res = await dispatcher.dispatch("shell", {"command": "rm -rf /"})
        assert hard_res.ok is False
        assert fake_shell.executed == []

        # 2. System shutdown pauses for PIN even though approvals_mode == "off"
        with use_execution_context(ctx):
            dispatch_task = asyncio.create_task(
                dispatcher.dispatch("shell", {"command": "shutdown /s /t 0"})
            )
            await asyncio.sleep(0.05)

            pending = store.list_approvals(status="pending", limit=10)
            assert len(pending) == 1
            ap = pending[0]
            assert ap.requires_pin is True
            assert ap.pin_category == "system_power"

            # Wrong PIN rejected without closing waiter
            ok_bad, msg_bad = gw.verify_and_resolve_approval(ap.approval_id, approved=True, pin="9999")
            assert ok_bad is False
            assert "incorrect" in msg_bad.lower()
            assert not dispatch_task.done()

            # Valid PIN verifies and proceeds
            ok_good, _ = gw.verify_and_resolve_approval(
                ap.approval_id, approved=True, pin="2468", scope="always"
            )
            assert ok_good is True
            res = await asyncio.wait_for(dispatch_task, timeout=2.0)
            assert res.ok is True
            assert fake_shell.executed == ["shutdown /s /t 0"]

        # 3. Subsequent shutdown STILL asks for PIN (system_power never saved as permanent always-allow)
        with use_execution_context(ctx):
            t2 = asyncio.create_task(dispatcher.dispatch("shell", {"command": "shutdown /r /t 0"}))
            await asyncio.sleep(0.05)
            p2 = store.list_approvals(status="pending", limit=10)
            assert len(p2) == 1 and p2[0].requires_pin is True
            gw.verify_and_resolve_approval(p2[0].approval_id, approved=False)
            res2 = await asyncio.wait_for(t2, timeout=2.0)
            assert res2.ok is False
    finally:
        store.close()


@pytest.mark.asyncio
async def test_telegram_channel_pin_challenge_flow_executes_after_valid_pin(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr("hermclaw.dashboard.channels_manager.hermclaw_home", lambda: tmp_path)

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")

    store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    store.set_security_pin("2468")
    sen = SentinelGateway(store=store, approval_gate_mode="smart", approval_timeout_seconds=5.0)
    fake_shell = _FakeShellTool()
    dispatcher = ToolDispatcher(
        approval_gate=ApprovalGate(ApprovalsConfig(mode="smart")),
        sentinel=sen,
    )
    dispatcher.register(fake_shell)

    class _FakeMem:
        async def a_get_session(self, sid: str):
            return {"session_id": sid}

        async def a_create_session(self, channel: str, model: str) -> str:
            return "sess_tg_pin"

    class _FakeAgent:
        def __init__(self) -> None:
            self.model_config = ModelConfig(provider="openai_compat", model_name="openrouter/auto")
            self.turns_called = 0

        async def run_turn(self, session_id: str, user_message: str, execution_context=None):
            self.turns_called += 1
            sen.begin_task_lock(
                user_prompt=user_message,
                context=execution_context,
                workspace=str(tmp_path),
                registered_tools=["shell"],
            )
            with use_execution_context(execution_context):
                tool_res = await dispatcher.dispatch("shell", {"command": "shutdown /s /t 0"})

            class _Res:
                text = f"Outcome: {tool_res.output if tool_res.ok else tool_res.error}"
                stop_reason = "stop"

            return _Res()

    class _FakeRuntime:
        def __init__(self) -> None:
            self.memory_store = _FakeMem()
            self.agent = _FakeAgent()
            self.sentinel = sen

    svc._runtime = _FakeRuntime()

    class _FakeAdapter:
        def __init__(self) -> None:
            self.sent: list[OutgoingMessage] = []

        async def send_typing(self, _cid: str) -> None:
            pass

        async def send(self, msg: OutgoingMessage) -> None:
            self.sent.append(msg)

    adapter = _FakeAdapter()
    mgr = svc._channel_manager
    mgr._adapters["telegram"] = adapter
    on_receive = mgr._make_on_receive("telegram")

    try:
        # Step 1: User asks on Telegram to shut down laptop
        t_turn = asyncio.create_task(
            on_receive(IncomingMessage(text="shutdown my laptop", channel="telegram", external_user_id="999001"))
        )
        await asyncio.sleep(0.08)

        # Must NOT enter Emergency Containment; instead sends Security PIN prompt!
        assert sen.emergency_controller.get_state()["mode"] == "normal"
        assert any("Security PIN Required" in m.text for m in adapter.sent)
        assert not t_turn.done()

        # Step 2: Wrong PIN rejected cleanly without reaching LLM
        prev_turns = svc._runtime.agent.turns_called
        await on_receive(IncomingMessage(text="0000", channel="telegram", external_user_id="999001"))
        assert "Incorrect Security PIN" in adapter.sent[-1].text
        assert svc._runtime.agent.turns_called == prev_turns
        assert not t_turn.done()

        # Step 3: Valid PIN verifies, unblocks shutdown tool, and replies cleanly
        await on_receive(IncomingMessage(text="2468", channel="telegram", external_user_id="999001"))
        await asyncio.wait_for(t_turn, timeout=2.0)

        assert fake_shell.executed == ["shutdown /s /t 0"]
        assert any("Security PIN verified" in m.text for m in adapter.sent)
        assert any("EXECUTED:shutdown /s /t 0" in m.text for m in adapter.sent)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_dashboard_pin_api_and_two_way_phone_pin_approval(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.sentinel_api.resolve_dashboard_home", lambda _svc: tmp_path)
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})

    sen = get_or_create_sentinel(svc)
    sen.approval_timeout_seconds = 5.0

    # 1. Verify UI HTML/JS expose PIN management & modal inputs
    idx_res = client.get("/")
    js_res = client.get("/static/js/sentinel.js")
    assert idx_res.status_code == 200 and "card-sentinel-pin" in idx_res.text
    assert "modal-ap-pin-section" in idx_res.text
    assert js_res.status_code == 200 and "/api/sentinel/pin" in js_res.text

    # 2. Unconfigured flow: PIN-required approval provides OTP hint to authenticated Dashboard,
    # and user can approve using new_pin ("Save New PIN & Allow")
    ctx = ExecutionContext(agent_id="primary", principal_id="owner:local", task_id="tsk_dash_pin", workspace_scope=str(tmp_path))
    dec = GatewayDecision(
        allowed=False,
        decision="require_approval",
        operation="execute",
        target_resource="shell",
        reason="shutdown command requires PIN",
        risk_score=65,
        risk_level="high",
    )
    w_task = asyncio.create_task(
        sen.request_human_approval(
            context=ctx,
            tool_name="shell",
            decision=dec,
            args={"command": "shutdown /s /t 0"},
            requires_pin=True,
            pin_category="system_power",
        )
    )
    await asyncio.sleep(0.05)

    approvals = client.get("/api/sentinel/approvals?status=pending").json()
    assert len(approvals) == 1
    ap_id = approvals[0]["approval_id"]
    assert approvals[0]["requires_pin"] is True
    assert approvals[0]["pin_hint"] and len(approvals[0]["pin_hint"]) == 6

    # Missing PIN rejected (403)
    bad_dec = client.post(f"/api/sentinel/approvals/{ap_id}/decide", json={"approved": True})
    assert bad_dec.status_code == 403

    # Save new PIN & Allow in one step
    ok_dec = client.post(
        f"/api/sentinel/approvals/{ap_id}/decide",
        json={"approved": True, "new_pin": "5678"},
    )
    assert ok_dec.status_code == 200
    assert (await asyncio.wait_for(w_task, timeout=2.0))[0] is True
    assert client.get("/api/sentinel/pin").json()["configured"] is True

    # 3. Changing/clearing PIN enforces current_pin; 2-way Telegram /approve requires PIN
    assert client.post("/api/sentinel/pin", json={"pin": "9999", "current_pin": "wrong"}).status_code == 403
    assert client.post("/api/sentinel/pin", json={"pin": "9999", "current_pin": "5678"}).status_code == 200

    # Configure fake Telegram alert notifier on gateway to verify /approve <id> <pin>
    sen.alert_notifier.settings = AlertSettings(
        enabled=True,
        notify_on_approval=True,
        remote_control_enabled=True,
        telegram_chat_id="999001",
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot-tok")
    sent_calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"ok": True, "result": {}}

        def raise_for_status(self):
            pass

    class _FakeCli:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            pass

        async def post(self, url: str, json: dict[str, Any]):
            sent_calls.append((url.rsplit("/", 1)[-1], json))
            return _FakeResp()

    sen.alert_notifier._client_factory = _FakeCli

    w2 = asyncio.create_task(
        sen.request_human_approval(
            context=ctx,
            tool_name="shell",
            decision=dec,
            args={"command": "Stop-Computer"},
            requires_pin=True,
            pin_category="system_power",
        )
    )
    await asyncio.sleep(0.05)
    ap2_id = client.get("/api/sentinel/approvals?status=pending").json()[0]["approval_id"]

    # 1-tap button without PIN denied safely
    tap_res = await sen.alert_notifier.handle_telegram_update({
        "update_id": 1,
        "callback_query": {
            "id": "cb1",
            "from": {"id": 999001},
            "message": {"message_id": 10, "chat": {"id": 999001}},
            "data": f"ap:once:{ap2_id}",
        },
    })
    assert tap_res["ok"] is False
    assert not w2.done()

    # /approve <id> <PIN> succeeds cleanly
    cmd_res = await sen.alert_notifier.handle_telegram_update({
        "update_id": 2,
        "message": {"message_id": 11, "chat": {"id": 999001}, "text": f"/approve {ap2_id} 9999"},
    })
    assert cmd_res["ok"] is True
    assert (await asyncio.wait_for(w2, timeout=2.0))[0] is True


@pytest.mark.asyncio
async def test_containment_pin_unlock_kill_switch_invariant_and_cloud_api_base(tmp_path: Path, monkeypatch) -> None:
    from hermclaw.brain.transports import build_transport

    # 1. build_transport resolves OpenRouter/NVIDIA canonical API base even if *_API_BASE env var is unset
    monkeypatch.delenv("OPENROUTER_API_BASE", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-123")
    tr = build_transport(ModelConfig(
        provider="openai_compat",
        model_name="openrouter/auto",
        api_key_env="OPENROUTER_API_KEY",
        api_base_env="OPENROUTER_API_BASE",
    ))
    assert "openrouter.ai/api/v1" in tr.api_base
    await tr.aclose()

    # 2. Interactive surface can unlock 'contained' state via valid Security PIN; kill_switch stays blocked
    store = SentinelStore(db_path=tmp_path / "sentinel.db", key_path=tmp_path / ".sentinel_key")
    store.set_security_pin("1357")
    gw = SentinelGateway(store=store, approval_gate_mode="off", approval_timeout_seconds=5.0)
    gw.event_listener = lambda _ev: None
    fake_shell = _FakeShellTool()
    dispatcher = ToolDispatcher(approval_gate=ApprovalGate(ApprovalsConfig(mode="off")), sentinel=gw)
    dispatcher.register(fake_shell)

    ctx = ExecutionContext(
        principal_id="owner:local",
        agent_id="primary",
        task_id="tsk_unlock_1",
        channel="web-dashboard",
        source_trust=TrustLevel.USER_AUTHORIZED,
        interactive_approver=True,
    )
    gw.emergency_controller.contain(reason="Prior stale containment", triggered_by="sentinel:behavioral_detector")
    assert gw.emergency_controller.get_state()["mode"] == "contained"

    try:
        with use_execution_context(ctx):
            t_run = asyncio.create_task(dispatcher.dispatch("shell", {"command": "shutdown /s /t 0"}))
            await asyncio.sleep(0.05)

            pending = store.list_approvals(status="pending", limit=10)
            assert len(pending) == 1
            assert pending[0].requires_pin is True
            assert pending[0].pin_category == "containment_unlock"

            ok, _ = gw.verify_and_resolve_approval(pending[0].approval_id, approved=True, pin="1357")
            assert ok is True
            res = await asyncio.wait_for(t_run, timeout=2.0)
            assert res.ok is True
            assert gw.emergency_controller.get_state()["mode"] == "normal"
            assert fake_shell.executed == ["shutdown /s /t 0"]

        # Kill Switch remains strictly non-bypassable even with interactive UI
        gw.emergency_controller.activate_kill_switch(reason="Manual emergency", triggered_by="operator")
        with use_execution_context(ctx):
            ks_res = await dispatcher.dispatch("shell", {"command": "shutdown /s /t 0"})
        assert ks_res.ok is False
        assert "kill switch" in (ks_res.error or "").lower()
    finally:
        store.close()
