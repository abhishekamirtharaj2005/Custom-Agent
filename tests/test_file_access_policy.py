"""Tests for File Access Control (`all` | `selected` | `none`),
SENTINEL/ToolDispatcher/runtime enforcement, config persistence, and Dashboard API/UI.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from hermclaw.brain.profiles import ProfileManager
from hermclaw.config import HermclawConfig, load_config
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.runtime import build_agent_runtime
from hermclaw.security.file_policy import (
    FILE_ACCESS_MODE_INFO,
    FILE_ACCESS_MODES,
    FileAccessPolicy,
    extract_shell_file_paths,
    normalize_folder_list,
    normalize_folder_token,
)
from hermclaw.sentinel.models import ExecutionContext, use_execution_context
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher


# ---------------------------------------------------------------------------
# 1. Normalization, Shell Extraction & Policy Modes
# ---------------------------------------------------------------------------


def test_folder_normalization_and_shell_path_extraction(tmp_path: Path) -> None:
    folder_with_spaces = tmp_path / "My Notes Folder"
    folder_with_spaces.mkdir()

    assert normalize_folder_token("~") == "~"
    assert normalize_folder_token("~/") == "~"
    assert normalize_folder_token("") == ""

    raw = f'"{folder_with_spaces}"; {tmp_path / "other"}\n"{folder_with_spaces}"'
    norm = normalize_folder_list(raw)
    assert len(norm) == 2
    assert str(folder_with_spaces.resolve()) in norm

    win_cmd = r'type "C:\Users\alice\My Docs\secret.txt" && Get-Content D:\logs\app.log'
    extracted = extract_shell_file_paths(win_cmd)
    assert r"C:\Users\alice\My Docs\secret.txt" in extracted
    assert r"D:\logs\app.log" in extracted

    posix_cmd = "cat ~/.ssh/id_rsa /etc/passwd"
    posix_extracted = extract_shell_file_paths(posix_cmd)
    assert "~/.ssh/id_rsa" in posix_extracted
    assert "/etc/passwd" in posix_extracted


def test_file_access_policy_three_modes(tmp_path: Path) -> None:
    dir_a = tmp_path / "alpha"
    dir_a_sub = dir_a / "nested"
    dir_b = tmp_path / "beta"
    dir_a_sub.mkdir(parents=True)
    dir_b.mkdir(parents=True)

    # 1. All Folders
    p_all = FileAccessPolicy(mode="all", workspace_dir=str(dir_a))
    dec_all = p_all.check_path(str(dir_b / "file.txt"))
    assert dec_all.allowed is True
    assert dec_all.mode == "all"
    assert p_all.stats["paths_allowed"] == 1

    # 2. Selected Folders — empty list denies everything
    p_empty = FileAccessPolicy(mode="selected", allowed_folders=[], workspace_dir=str(dir_a))
    assert p_empty.check_path(str(dir_a / "a.txt")).allowed is False
    assert p_empty.check_tool_call("list_dir", {}).allowed is False

    # 3. Selected Folders — configured allowlist permits only dir_a & subfolders
    p_sel = FileAccessPolicy(mode="selected", allowed_folders=[str(dir_a)], workspace_dir=str(dir_a))
    assert p_sel.check_path(str(dir_a_sub / "ok.md")).allowed is True
    assert p_sel.check_path(str(dir_b / "secret.md")).allowed is False
    assert p_sel.check_tool_call("file_read", {"path": str(dir_b / "secret.md")}, extracted_paths=[str(dir_b / "secret.md")]).allowed is False
    assert p_sel.check_tool_call("shell", {"command": f'Get-Content "{dir_b / "secret.md"}"'}).allowed is False
    assert p_sel.check_tool_call("shell", {"command": f'type "{dir_a_sub / "ok.md"}"'}).allowed is True

    # 4. No Folders — blocks all file tools and file shell commands, permits non-file echo
    p_none = FileAccessPolicy(mode="none", allowed_folders=[str(dir_a)], workspace_dir=str(dir_a))
    assert p_none.check_path(str(dir_a_sub / "ok.md")).allowed is False
    assert p_none.check_tool_call("file_read", {"path": str(dir_a_sub / "ok.md")}, extracted_paths=[str(dir_a_sub / "ok.md")]).allowed is False
    assert p_none.check_tool_call("list_dir", {}).allowed is False
    assert p_none.check_tool_call("git", {"action": "status"}).allowed is False
    assert p_none.check_tool_call("shell", {"command": "cat /etc/hosts"}).allowed is False
    assert p_none.check_tool_call("shell", {"command": "echo hello world"}).allowed is True

    with pytest.raises(ValueError):
        p_none.update(mode="invalid_mode")


# ---------------------------------------------------------------------------
# 2. Runtime + SENTINEL End-to-End Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runtime_and_sentinel_enforce_file_access_modes(tmp_path: Path, anthropic_key_env) -> None:
    allowed_dir = tmp_path / "allowed_work"
    other_dir = tmp_path / "other_private"
    sub_scope = tmp_path / "subagent_sandbox"
    locked_dir = tmp_path / "personal_locked"
    allowed_dir.mkdir()
    other_dir.mkdir()
    sub_scope.mkdir()
    locked_dir.mkdir()

    (other_dir / "other.txt").write_text("other content", encoding="utf-8")
    (locked_dir / "vault.txt").write_text("locked secret", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=123", encoding="utf-8")

    cfg = HermclawConfig.model_validate({
        "brain": {
            "model": {
                "provider": "anthropic",
                "model_name": "claude-sonnet-4-6",
                "api_key_env": "ANTHROPIC_API_KEY",
            }
        },
        "tools": {
            "shell_enabled": True,
            "approvals": {"mode": "off"},
            "file_access": {
                "mode": "all",
                "allowed_folders": [str(allowed_dir)],
            },
        },
        "sentinel": {
            "protected_paths": [str(locked_dir)],
        },
    })

    rt = await build_agent_runtime("default", cfg, ProfileManager(home=tmp_path))
    try:
        assert rt.file_policy is not None
        assert rt.file_policy.mode == "all"
        assert rt.tool_dispatcher.file_policy is rt.file_policy
        assert rt.sentinel.permissions.file_policy is rt.file_policy

        # 1. All Folders: reading normal folders works across any directory
        res_other = await rt.tool_dispatcher.dispatch("file_read", {"path": str(other_dir / "other.txt")})
        assert res_other.ok is True
        assert "other content" in res_other.output

        # 2. Selected Folders (positive): allowed_dir write/read succeeds
        rt.file_policy.update(mode="selected", allowed_folders=[str(allowed_dir)])
        rt.sentinel.bump_policy_epoch()

        res_write_ok = await rt.tool_dispatcher.dispatch(
            "file_write",
            {"path": str(allowed_dir / "hello.txt"), "content": "hi from selected"},
        )
        assert res_write_ok.ok is True
        res_read_ok = await rt.tool_dispatcher.dispatch("file_read", {"path": str(allowed_dir / "hello.txt")})
        assert res_read_ok.ok is True
        assert "hi from selected" in res_read_ok.output

        # 3. No Folders (positive): non-file shell command still runs before denial burst
        rt.file_policy.update(mode="none")
        rt.sentinel.bump_policy_epoch()

        res_none_echo = await rt.tool_dispatcher.dispatch("shell", {"command": "echo safe_nonfile_command"})
        assert res_none_echo.ok is True
        assert "safe_nonfile_command" in res_none_echo.output

        # 4. No Folders (negative): all file tools and file shell commands blocked
        res_none_read = await rt.tool_dispatcher.dispatch("file_read", {"path": str(allowed_dir / "hello.txt")})
        assert res_none_read.ok is False
        assert "No Folders" in (res_none_read.error or "")

        res_none_list = await rt.tool_dispatcher.dispatch("list_dir", {"path": str(allowed_dir)})
        assert res_none_list.ok is False

        res_none_shell_file = await rt.tool_dispatcher.dispatch("shell", {"command": "Get-Content foo.txt"})
        assert res_none_shell_file.ok is False

        # 5. Selected Folders (negative): outside allowed_dir blocked across file_read and shell
        rt.file_policy.update(mode="selected", allowed_folders=[str(allowed_dir)])
        rt.sentinel.bump_policy_epoch()

        res_other_blocked = await rt.tool_dispatcher.dispatch("file_read", {"path": str(other_dir / "other.txt")})
        assert res_other_blocked.ok is False
        assert "Selected Folders" in (res_other_blocked.error or "")

        res_shell_blocked = await rt.tool_dispatcher.dispatch("shell", {"command": f'cat "{other_dir / "other.txt"}"'})
        assert res_shell_blocked.ok is False

        # 6. All Folders mandatory guards: locked folders, .env, & subagent workspace_scope stay blocked!
        rt.file_policy.update(mode="all")
        rt.sentinel.bump_policy_epoch()

        res_locked = await rt.tool_dispatcher.dispatch("file_read", {"path": str(locked_dir / "vault.txt")})
        assert res_locked.ok is False

        res_env = await rt.tool_dispatcher.dispatch("file_read", {"path": str(tmp_path / ".env")})
        assert res_env.ok is False

        with use_execution_context(ExecutionContext(workspace_scope=str(sub_scope))):
            res_sub_escape = await rt.tool_dispatcher.dispatch("file_read", {"path": str(other_dir / "other.txt")})
            assert res_sub_escape.ok is False
    finally:
        await rt.aclose()


# ---------------------------------------------------------------------------
# 3. Dashboard REST API, Diagnostics, Raw YAML Hot-Reload & UI Markup
# ---------------------------------------------------------------------------


def test_dashboard_file_access_api_roundtrip_and_ui(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)

    folder_a = tmp_path / "projects"
    folder_b = tmp_path / "private_docs"
    locked = tmp_path / "locked_vault"
    folder_a.mkdir()
    folder_b.mkdir()
    locked.mkdir()

    fake_policy = FileAccessPolicy(mode="all", workspace_dir=str(folder_a))
    fake_runtime = SimpleNamespace(
        paths=SimpleNamespace(root=tmp_path / "profiles" / "default"),
        file_policy=fake_policy,
        tool_dispatcher=ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), file_policy=fake_policy),
        sentinel=None,
        agent=SimpleNamespace(),
    )
    svc = DashboardService(config_path=cfg_path)
    svc._runtime = fake_runtime

    app = create_dashboard_app(config_path=cfg_path, service=svc)
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    # 1. UI HTML and JS include File Access Control card + all 3 modes
    html = client.get("/").text
    assert 'id="card-fileaccess-settings"' in html
    assert 'id="fileaccess-mode-select"' in html
    for m in FILE_ACCESS_MODES:
        assert f'data-file-mode="{m}"' in html
        assert FILE_ACCESS_MODE_INFO[m]["label"] in html
    assert 'id="fileaccess-selected-panel"' in html
    assert 'id="fileaccess-test-path-input"' in html
    assert 'id="btn-save-fileaccess-config"' in html

    js = client.get("/static/js/dashboard.js").text
    for sym in (
        "loadFileAccessSettings",
        "saveFileAccessSettings",
        "setupFileAccessHandlers",
        "runFileAccessPathTest",
        "renderFileAccessSettingsUI",
    ):
        assert sym in js

    sentinel_js = client.get("/static/js/sentinel.js").text
    assert "loadFileAccessSettings" in sentinel_js

    # 2. GET initial settings
    get_res = client.get("/api/settings/file-access")
    assert get_res.status_code == 200
    body_init = get_res.json()
    assert body_init["mode"] == "all"
    assert isinstance(body_init["presets"], list) and len(body_init["presets"]) >= 1

    # 3. POST selected mode persists to YAML and hot-updates runtime + fallback SENTINEL
    post_sel = client.post("/api/settings/file-access", json={
        "mode": "selected",
        "allowed_folders": [str(folder_a)],
    })
    assert post_sel.status_code == 200, post_sel.text
    sel_data = post_sel.json()
    assert sel_data["mode"] == "selected"
    assert sel_data["allowed_folders"] == [str(folder_a.resolve())]
    assert fake_policy.mode == "selected"
    assert fake_policy.allowed_folders == [str(folder_a.resolve())]

    reloaded = load_config(cfg_path)
    assert reloaded.valid and reloaded.config is not None
    assert reloaded.config.tools.file_access.mode == "selected"
    assert reloaded.config.tools.file_access.allowed_folders == [str(folder_a.resolve())]

    # 4. Path tester endpoint respects selected folders & mandatory protected paths
    test_allow = client.post("/api/settings/file-access/test", json={"path": str(folder_a / "app.py")})
    assert test_allow.status_code == 200 and test_allow.json()["allowed"] is True

    test_deny = client.post("/api/settings/file-access/test", json={"path": str(folder_b / "secret.txt")})
    assert test_deny.status_code == 200 and test_deny.json()["allowed"] is False

    test_prot = client.post("/api/settings/file-access/test", json={
        "path": str(tmp_path / ".env"),
        "mode": "all",
    })
    assert test_prot.status_code == 200
    assert test_prot.json()["allowed"] is False
    assert test_prot.json()["protected"] is True

    # 5. Switch to "none" cleanly & check diagnostics output
    post_none = client.post("/api/settings/file-access", json={"mode": "none"})
    assert post_none.status_code == 200 and post_none.json()["mode"] == "none"
    assert fake_policy.mode == "none"

    test_none = client.post("/api/settings/file-access/test", json={"path": str(folder_a / "app.py")})
    assert test_none.status_code == 200 and test_none.json()["allowed"] is False

    diag = client.get("/api/doctor")
    assert diag.status_code == 200
    checks = diag.json().get("checks", [])
    fa_checks = [c for c in checks if c.get("name") == "File Access Policy"]
    assert len(fa_checks) == 1 and fa_checks[0]["passed"] is True

    # Raw YAML config edit also hot-reloads file_policy back to "all"
    raw_yaml = client.get("/api/config").json()["raw_yaml"]
    updated_yaml = raw_yaml.replace("mode: none", "mode: all")
    raw_res = client.post("/api/config", json={"yaml_content": updated_yaml})
    assert raw_res.status_code == 200 and raw_res.json()["accepted"] is True
    assert fake_policy.mode == "all"

    # 6. Validation errors return HTTP 400
    assert client.post("/api/settings/file-access", json={"mode": "bogus"}).status_code == 400
    assert client.post("/api/settings/file-access/test", json={"path": "   "}).status_code == 400
