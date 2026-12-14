from __future__ import annotations

from hermclaw.security.secrets import redact, resolve_env_ref
from hermclaw.tools.approvals import build_approval_gate
from hermclaw.tools.base import ToolDispatcher, check_dangerous_command
from hermclaw.tools.shell import ShellTool


def test_dangerous_command_detection() -> None:
    is_hardline, is_dangerous, _ = check_dangerous_command("rm -rf /")
    assert is_hardline and is_dangerous  # catastrophic -- blocked even in "off" mode

    is_hardline, is_dangerous, _ = check_dangerous_command("DELETE FROM users")
    assert not is_hardline and is_dangerous  # dangerous (needs approval), but not catastrophic -- allowed in explicit "off" mode

    is_hardline, is_dangerous, _ = check_dangerous_command("ls -la")
    assert not is_hardline and not is_dangerous

    is_hardline, is_dangerous, _ = check_dangerous_command("DELETE FROM users WHERE id=1")
    assert not is_hardline and not is_dangerous  # scoped by WHERE -- not flagged at all


async def test_hardline_pattern_blocked_even_in_off_mode() -> None:
    gate = build_approval_gate(mode="off")
    dispatcher = ToolDispatcher(gate)
    dispatcher.register(ShellTool(backend="local"))
    result = await dispatcher.dispatch("shell", {"command": "rm -rf /"})
    assert result.ok is False


async def test_normal_command_executes_in_off_mode() -> None:
    gate = build_approval_gate(mode="off")
    dispatcher = ToolDispatcher(gate)
    dispatcher.register(ShellTool(backend="local"))
    result = await dispatcher.dispatch("shell", {"command": "echo security-test-marker"})
    assert result.ok is True
    assert "security-test-marker" in result.output


async def test_manual_mode_denies_without_approval_callback() -> None:
    gate = build_approval_gate(mode="manual")
    dispatcher = ToolDispatcher(gate)
    dispatcher.register(ShellTool(backend="local"))
    result = await dispatcher.dispatch("shell", {"command": "echo should-not-run"})
    # Fail-closed: no confirm callback wired up means nothing gets approved.
    assert result.ok is False


async def test_manual_mode_respects_approval_callback(monkeypatch) -> None:
    approved = {"value": False}

    async def always_approve(tool_name, args):
        approved["value"] = True
        return True

    gate = build_approval_gate(mode="manual", confirm_callback=always_approve)
    dispatcher = ToolDispatcher(gate)
    dispatcher.register(ShellTool(backend="local"))
    result = await dispatcher.dispatch("shell", {"command": "echo approved-run"})
    assert approved["value"] is True
    assert result.ok is True


def test_redact_hides_secret_looking_values() -> None:
    data = {"bot_token_env": "TELEGRAM_BOT_TOKEN", "api_key": "sk-abc123", "nested": {"password": "hunter2", "ok": "fine"}}
    redacted = redact(data)
    assert redacted["api_key"] != "sk-abc123"
    assert redacted["nested"]["password"] != "hunter2"
    assert redacted["nested"]["ok"] == "fine"


def test_resolve_env_ref_reads_actual_environment(monkeypatch) -> None:
    monkeypatch.setenv("HERMCLAW_TEST_SECRET", "the-real-value")
    assert resolve_env_ref("HERMCLAW_TEST_SECRET") == "the-real-value"
    assert resolve_env_ref("HERMCLAW_TEST_SECRET_NOT_SET") is None


def test_filesystem_scope_sets_working_directory() -> None:
    import asyncio
    import os
    from pathlib import Path

    async def run() -> None:
        gate = build_approval_gate(mode="off")
        dispatcher = ToolDispatcher(gate)
        import tempfile

        scope = tempfile.mkdtemp()
        dispatcher.register(ShellTool(backend="local", filesystem_scope=scope))
        cmd = "(Get-Location).Path" if os.name == "nt" else "pwd"
        result = await dispatcher.dispatch("shell", {"command": cmd})
        assert result.ok
        assert Path(result.output.strip()).resolve() == Path(scope).resolve()

    asyncio.run(run())


def test_shell_tool_rejects_unknown_backend() -> None:
    try:
        ShellTool(backend="not-a-real-backend")
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_build_llm_smart_classifier_decisions_cache_and_fail_safe() -> None:
    import asyncio
    from hermclaw.brain.transports.fake import FakeTransport, text_response
    from hermclaw.tools.approvals import build_llm_smart_classifier

    async def run() -> None:
        transport = FakeTransport(responses=[
            text_response("SAFE"),
            text_response("RISKY - modifies system boot files"),
            text_response("UNCERTAIN"),
        ])
        clf = build_llm_smart_classifier(transport, timeout_s=2.0)

        # 1. Pre-screen skips LLM on benign reads/workspace edits & simple status checks
        assert await clf("file_read", {"path": "notes.md"}) is False
        assert await clf("file_write", {"path": "notes.md", "content": "hi"}) is False
        assert await clf("shell", {"command": "git status"}) is False
        assert len(transport.calls) == 0

        # 2. Pre-screen flags known dangerous patterns immediately without spending LLM tokens
        assert await clf("shell", {"command": "rm -rf ./dist"}) is True
        assert len(transport.calls) == 0

        # 3. Ambiguous command invokes judge once for SAFE and caches identical call
        assert await clf("shell", {"command": "python custom_report.py"}) is False
        assert await clf("shell", {"command": "python custom_report.py"}) is False
        assert len(transport.calls) == 1

        # 4. Different command gets evaluated; RISKY -> True; UNCERTAIN -> True
        assert await clf("shell", {"command": "powershell custom_sys_edit.ps1"}) is True
        assert await clf("shell", {"command": "powershell weird_script.ps1"}) is True
        assert len(transport.calls) == 3

        # 5. Offline/transport error degrades to False by default so SENTINEL decides,
        #    while explicit fail_on_transport_error=True escalates to user.
        class _OfflineTransport:
            async def send(self, *args, **kwargs):
                raise RuntimeError("HTTP 403 / connection refused")

        offline_clf = build_llm_smart_classifier(_OfflineTransport(), timeout_s=2.0)
        assert await offline_clf("shell", {"command": "unknown_tool_no_response_left"}) is False
        strict_clf = build_llm_smart_classifier(_OfflineTransport(), timeout_s=2.0, fail_on_transport_error=True)
        assert await strict_clf("shell", {"command": "unknown_tool_no_response_left"}) is True

    asyncio.run(run())


def test_local_subprocess_job_sandbox_and_cloud_backends(monkeypatch) -> None:
    import asyncio
    import os
    from hermclaw.tools.backends.local import run_local_command, scoped_env
    from hermclaw.tools.backends.stubs import (
        run_daytona_command,
        run_modal_command,
        run_singularity_command,
    )

    async def run() -> None:
        cmd = "Start-Sleep -Milliseconds 120; echo sandbox_ok" if os.name == "nt" else "echo sandbox_ok"
        res = await run_local_command(cmd, env=scoped_env())
        assert res.ok is True
        assert "sandbox_ok" in res.output
        if os.name == "nt":
            assert res.metadata.get("job_sandboxed") is True

        # Unconfigured cloud/container adapters return crisp actionable errors instead of crashing
        sing_res = await run_singularity_command("echo hi")
        assert sing_res.ok is False and "Singularity/Apptainer" in (sing_res.error or "")

        monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
        mod_res = await run_modal_command("echo hi")
        assert mod_res.ok is False and "MODAL_TOKEN_ID" in (mod_res.error or "")

        monkeypatch.delenv("DAYTONA_API_KEY", raising=False)
        day_unconf = await run_daytona_command("echo hi")
        assert day_unconf.ok is False and "DAYTONA_API_KEY" in (day_unconf.error or "")

        # Daytona configured path runs REST sandbox toolbox call cleanly
        monkeypatch.setenv("DAYTONA_API_KEY", "dt_test_key")
        monkeypatch.setenv("DAYTONA_WORKSPACE_ID", "ws_demo_1")

        class _FakeResp:
            status_code = 200
            content = b"{}"

            def raise_for_status(self) -> None:
                pass

            def json(self):
                return {"exitCode": 0, "result": "DAYTONA_OK", "stderr": ""}

        class _FakeClient:
            def __init__(self, *a, **kw) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def post(self, url, headers=None, json=None):
                assert "ws_demo_1/toolbox/process/execute" in url
                assert headers["Authorization"] == "Bearer dt_test_key"
                return _FakeResp()

        monkeypatch.setattr("hermclaw.tools.backends.stubs.httpx.AsyncClient", _FakeClient)
        day_ok = await run_daytona_command("python --version")
        assert day_ok.ok is True
        assert "DAYTONA_OK" in day_ok.output
        assert day_ok.metadata.get("backend") == "daytona"

    asyncio.run(run())


def test_dashboard_execution_backend_api_and_modular_ui(tmp_path, monkeypatch) -> None:
    from pathlib import Path
    from fastapi.testclient import TestClient
    from hermclaw.config import load_config
    from hermclaw.dashboard.server import create_dashboard_app
    from hermclaw.dashboard.service import DashboardService
    from hermclaw.tools.shell import ShellTool

    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")

    class _FakeRt:
        def __init__(self) -> None:
            self.tool_dispatcher = type("_Disp", (), {"_tools": {"shell": ShellTool(backend="local")}})()

    svc._runtime = _FakeRt()
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    with TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"}) as client:
        # 1. Modular JS bundles cleanly via /static/js/dashboard.js and HTML contains card
        js_bundle = client.get("/static/js/dashboard.js")
        assert js_bundle.status_code == 200
        assert "loadExecutionBackendSettings" in js_bundle.text
        assert "loadChannelsSettings" in js_bundle.text
        assert "setupCommandPalette" in js_bundle.text
        assert (Path(__file__).resolve().parents[2] / "hermclaw" / "dashboard" / "static" / "js" / "modules" / "04_settings_policies.js").is_file()
        assert "card-execution-backend" in client.get("/").text

        # 2. Execution backend settings GET & live POST update
        st = client.get("/api/settings/execution-backend")
        assert st.status_code == 200 and st.json()["backend"] == "local"

        upd = client.post(
            "/api/settings/execution-backend",
            json={"backend": "docker", "docker_image": "python:3.11-slim", "docker_network": "none"},
        )
        assert upd.status_code == 200
        assert upd.json()["ok"] is True and upd.json()["backend"] == "docker"
        assert svc._runtime.tool_dispatcher._tools["shell"].backend == "docker"
        assert load_config(cfg_path).config.tools.backend == "docker"
