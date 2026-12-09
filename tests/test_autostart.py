"""Tests for OS Auto-Start manager, Dashboard Settings ON/OFF API/UI, and CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from hermclaw import autostart
from hermclaw.cli import app as cli_app
from hermclaw.config import load_config
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService


def test_autostart_command_builder_and_registry_backends(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(autostart, "hermclaw_home", lambda: tmp_path)

    # Validation checks
    with pytest.raises(ValueError):
        autostart.build_autostart_command(mode="invalid")
    with pytest.raises(ValueError):
        autostart.build_autostart_command(profile="bad profile; rm -rf /")

    cmd_dash = autostart.build_autostart_command(mode="dashboard", profile="default")
    assert "hermclaw.autostart" in cmd_dash
    assert "--mode dashboard" in cmd_dash

    # 1. Mock Windows Registry backend (never touches real HKCU)
    reg_store: dict[str, Optional[str]] = {"val": None}
    monkeypatch.setattr(autostart, "_platform_name", lambda: "windows")
    monkeypatch.setattr(autostart, "_win_read_run_value", lambda: reg_store["val"])
    monkeypatch.setattr(autostart, "_win_write_run_value", lambda c: reg_store.__setitem__("val", c))
    monkeypatch.setattr(autostart, "_win_delete_run_value", lambda: reg_store.__setitem__("val", None))

    st0 = autostart.get_autostart_status()
    assert st0["enabled"] is False
    assert "Windows Registry" in st0["mechanism"]

    st1 = autostart.set_autostart_enabled(True, mode="dashboard", profile="default")
    assert st1["enabled"] is True
    assert st1["mode"] == "dashboard"
    assert reg_store["val"] is not None

    st2 = autostart.set_autostart_enabled(False)
    assert st2["enabled"] is False
    assert reg_store["val"] is None

    # 2. Linux XDG desktop backend
    monkeypatch.setattr(autostart, "_platform_name", lambda: "linux")
    xdg_dir = tmp_path / "autostart"
    lx_on = autostart.set_autostart_enabled(True, mode="serve", target_dir=xdg_dir)
    assert lx_on["enabled"] is True
    assert lx_on["mode"] == "serve"
    desktop_file = xdg_dir / "hermclaw.desktop"
    assert desktop_file.exists()
    assert "--mode serve" in desktop_file.read_text(encoding="utf-8")
    lx_off = autostart.set_autostart_enabled(False, target_dir=xdg_dir)
    assert lx_off["enabled"] is False
    assert not desktop_file.exists()


def test_dashboard_autostart_api_ui_and_cli(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr(autostart, "hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)

    fake_state: dict[str, Optional[str]] = {"val": None}
    monkeypatch.setattr(autostart, "_platform_name", lambda: "windows")
    monkeypatch.setattr(autostart, "_win_read_run_value", lambda: fake_state["val"])
    monkeypatch.setattr(autostart, "_win_write_run_value", lambda c: fake_state.__setitem__("val", c))
    monkeypatch.setattr(autostart, "_win_delete_run_value", lambda: fake_state.__setitem__("val", None))

    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()

    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {token}"})

        # Verify UI contains ON/OFF controls
        idx = client.get("/")
        js = client.get("/static/js/dashboard.js")
        assert idx.status_code == 200 and "card-autostart-settings" in idx.text
        assert "btn-autostart-on" in idx.text and "btn-autostart-off" in idx.text
        assert js.status_code == 200 and "/api/settings/autostart" in js.text

        # Default OFF
        st = client.get("/api/settings/autostart")
        assert st.status_code == 200
        assert st.json()["enabled"] is False

        # Turn ON (dashboard mode)
        on_res = client.post("/api/settings/autostart", json={"enabled": True, "mode": "dashboard"})
        assert on_res.status_code == 200
        assert on_res.json()["enabled"] is True
        assert on_res.json()["mode"] == "dashboard"
        assert fake_state["val"] is not None

        # Switch to serve mode
        srv_res = client.post("/api/settings/autostart", json={"enabled": True, "mode": "serve"})
        assert srv_res.status_code == 200
        assert srv_res.json()["mode"] == "serve"

        # Invalid mode rejected cleanly
        bad_res = client.post("/api/settings/autostart", json={"enabled": True, "mode": "invalid"})
        assert bad_res.status_code == 400

        # Turn OFF
        off_res = client.post("/api/settings/autostart", json={"enabled": False})
        assert off_res.status_code == 200
        assert off_res.json()["enabled"] is False
        assert fake_state["val"] is None

    # CLI autostart subcommand checks
    r_on = CliRunner().invoke(cli_app, ["autostart", "enable"])
    assert r_on.exit_code == 0 and "ON" in r_on.stdout
    r_off = CliRunner().invoke(cli_app, ["autostart", "disable"])
    assert r_off.exit_code == 0 and "OFF" in r_off.stdout


def test_autostart_serve_port_conflict_fallback_and_duplicate_skip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(Path.cwd())
    monkeypatch.setattr(autostart, "hermclaw_home", lambda: tmp_path)
    monkeypatch.setattr(autostart, "_platform_name", lambda: "windows")
    reg_store: dict[str, Optional[str]] = {"val": None}
    monkeypatch.setattr(autostart, "_win_read_run_value", lambda: reg_store["val"])
    monkeypatch.setattr(autostart, "_win_write_run_value", lambda c: reg_store.__setitem__("val", c))
    monkeypatch.setattr(autostart, "_win_delete_run_value", lambda: reg_store.__setitem__("val", None))

    # 1. Port 18789 busy triggers helpful warning in set_autostart_enabled(mode="serve")
    monkeypatch.setattr(autostart, "_is_tcp_port_open", lambda _h, port, **_kw: port == 18789)
    res_warn = autostart.set_autostart_enabled(True, mode="serve")
    assert "warning" in res_warn and "18789" in res_warn["warning"]

    # 2. Background runner falls back from busy 18789 to dashboard --no-open-browser cleanly
    seen_argv: list[list[str]] = []
    import hermclaw.cli as cli_mod

    monkeypatch.setattr(cli_mod, "main_entrypoint", lambda: seen_argv.append(list(autostart.sys.argv)))
    rc = autostart._run_background_entrypoint("serve", "default", None)
    assert rc == 0
    assert seen_argv == [["hermclaw", "--profile", "default", "dashboard", "--no-open-browser"]]
    assert autostart.os.environ.get("HERMCLAW_AUTOSTART_QUIET") == "1"

    # 3. Duplicate launch skips cleanly if dashboard port 18790 already open
    monkeypatch.setattr(autostart, "_is_tcp_port_open", lambda _h, port, **_kw: port == 18790)
    rc2 = autostart._run_background_entrypoint("dashboard", "default", None)
    assert rc2 == 0
    assert len(seen_argv) == 1
    assert "exiting duplicate starter" in (tmp_path / "logs" / "autostart.log").read_text(encoding="utf-8")
