"""Tests for global `hermclaw` CLI installation and safe CWD path handling."""

from __future__ import annotations

import os
from pathlib import Path

from typer.testing import CliRunner

from hermclaw.cli import app
from hermclaw.cli_installer import (
    install_global_cli,
    is_dir_on_path,
    is_safe_workspace_cwd,
    resolve_hermclaw_executable,
)


def test_is_dir_on_path_and_safe_workspace_cwd(tmp_path: Path) -> None:
    sample_dir = tmp_path / "bin"
    sample_dir.mkdir()
    sep = os.pathsep
    raw_env = f"{sample_dir}{os.sep}{sep}C:\\Other"
    assert is_dir_on_path(sample_dir, raw_env) is True
    assert is_dir_on_path(tmp_path / "missing", raw_env) is False

    assert is_safe_workspace_cwd(tmp_path) is True
    assert is_safe_workspace_cwd(Path.home()) is False
    if os.name == "nt":
        assert is_safe_workspace_cwd(Path("C:\\")) is False
        assert is_safe_workspace_cwd(Path(os.environ.get("WINDIR", r"C:\Windows"))) is False
    else:
        assert is_safe_workspace_cwd(Path("/")) is False
        assert is_safe_workspace_cwd(Path("/etc")) is False


def test_install_global_cli_and_typer_command(tmp_path: Path) -> None:
    src_exe, py_exe = resolve_hermclaw_executable()
    assert py_exe.exists()

    # 1. Native exe / symlink install
    out_bin = tmp_path / "local_bin"
    info = install_global_cli(bin_dir=out_bin, update_path=False)
    assert info["ok"] is True
    assert len(info["installed"]) >= 1
    assert all(Path(p).exists() for p in info["installed"])

    # 2. Fallback shim generation when no pre-built .exe wrapper exists
    if os.name == "nt":
        shim_bin = tmp_path / "shim_bin"
        info_shim = install_global_cli(
            bin_dir=shim_bin,
            src_exe=tmp_path / "nonexistent.bin",
            python_exe=py_exe,
            update_path=False,
        )
        assert (shim_bin / "hermclaw.cmd").exists()
        assert (shim_bin / "hermclaw.ps1").exists()
        assert "hermclaw.cli" in (shim_bin / "hermclaw.cmd").read_text(encoding="utf-8")
        assert info_shim["ok"] is True

    # 3. CLI command smoke test
    cli_bin = tmp_path / "cli_bin"
    res = CliRunner().invoke(app, ["install-cli", "--bin-dir", str(cli_bin), "--no-path"])
    assert res.exit_code == 0
    assert "Installed global Hermclaw CLI" in res.stdout
