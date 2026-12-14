"""Cross-platform global CLI launcher installer for Hermclaw."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import sys
from typing import Any, Optional


def resolve_hermclaw_executable() -> tuple[Optional[Path], Path]:
    """Locate the preferred Hermclaw CLI executable and backing Python interpreter.

    When running from an editable checkout whose ``.venv`` contains a working
    Hermclaw binary/interpreter, prefer that ``.venv`` so stale global or sibling
    virtualenvs do not shadow project dependencies.
    """
    repo_root = Path(__file__).resolve().parent.parent
    exe_name = "hermclaw.exe" if os.name == "nt" else "hermclaw"
    py_name = "python.exe" if os.name == "nt" else "python"

    venv_dir = repo_root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    venv_exe = venv_dir / exe_name
    venv_py = venv_dir / py_name
    if venv_py.exists() and venv_exe.exists():
        return (venv_exe, venv_py)

    cur_py = Path(sys.executable).resolve()
    cur_exe = cur_py.parent / exe_name
    return (cur_exe if cur_exe.exists() else None, cur_py)


def _norm_dir(p: Path | str) -> str:
    try:
        resolved = str(Path(os.path.expandvars(str(p))).expanduser().resolve())
    except OSError:
        resolved = str(p)
    return os.path.normcase(os.path.normpath(resolved.rstrip("\\/")))


def is_dir_on_path(target_dir: Path, raw_path: Optional[str]) -> bool:
    if not raw_path:
        return False
    target = _norm_dir(target_dir)
    for part in str(raw_path).split(os.pathsep):
        cleaned = part.strip().strip('"')
        if cleaned and _norm_dir(cleaned) == target:
            return True
    return False


def _ensure_windows_user_path(bin_dir: Path) -> bool:
    """Add *bin_dir* to HKCU\\Environment\\Path if missing from both Machine and User PATH."""
    if os.name != "nt":
        return False
    import ctypes
    import winreg

    machine_path = ""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            0,
            winreg.KEY_READ,
        ) as mkey:
            machine_path, _ = winreg.QueryValueEx(mkey, "Path")
    except OSError:
        machine_path = ""

    if is_dir_on_path(bin_dir, str(machine_path)):
        return False

    user_path = ""
    val_type = winreg.REG_EXPAND_SZ
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as ukey:
            user_path, val_type = winreg.QueryValueEx(ukey, "Path")
    except FileNotFoundError:
        user_path = ""
    except OSError:
        user_path = ""

    if is_dir_on_path(bin_dir, str(user_path)):
        return False

    parts = [p.strip() for p in str(user_path).split(";") if p.strip()]
    new_user_path = ";".join([str(bin_dir), *parts]) if parts else str(bin_dir)

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        "Environment",
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_CREATE_SUB_KEY,
    ) as wkey:
        reg_type = val_type if val_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ
        winreg.SetValueEx(wkey, "Path", 0, reg_type, new_user_path)

    # Notify top-level windows (Explorer / future shells) of environment update
    try:
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 3000, None
        )
    except Exception:
        pass
    return True


def is_safe_workspace_cwd(path: Optional[Path] = None) -> bool:
    """Return False when *path* is a filesystem root, home root, or OS system folder."""
    try:
        resolved = (path or Path.cwd()).resolve()
    except OSError:
        return False
    if len(resolved.parts) <= 1:
        return False
    try:
        if resolved == Path.home().resolve():
            return False
    except OSError:
        pass
    norm = resolved.as_posix().lower().rstrip("/")
    if os.name == "nt":
        win_dir = os.environ.get("WINDIR") or r"C:\Windows"
        try:
            win_norm = Path(win_dir).resolve().as_posix().lower().rstrip("/")
        except OSError:
            win_norm = "c:/windows"
        if norm == win_norm or norm.startswith(f"{win_norm}/"):
            return False
        for sys_prefix in ("c:/program files", "c:/program files (x86)", "c:/programdata"):
            if norm == sys_prefix or norm.startswith(f"{sys_prefix}/"):
                return False
    else:
        if norm in ("/tmp", "/private/tmp"):
            return False
        for sys_prefix in ("/bin", "/sbin", "/usr", "/etc", "/var", "/System"):
            if norm == sys_prefix.lower() or norm.startswith(f"{sys_prefix.lower()}/"):
                return False
    return True


def install_global_cli(
    *,
    bin_dir: Optional[Path] = None,
    src_exe: Optional[Path] = None,
    python_exe: Optional[Path] = None,
    update_path: bool = True,
) -> dict[str, Any]:
    """Install ``hermclaw`` into a global user bin directory usable from any folder."""
    target_bin = Path(bin_dir) if bin_dir is not None else (Path.home() / ".local" / "bin")
    target_bin.mkdir(parents=True, exist_ok=True)

    detected_exe, detected_py = resolve_hermclaw_executable()
    chosen_exe = Path(src_exe) if src_exe is not None else detected_exe
    chosen_py = Path(python_exe) if python_exe is not None else detected_py

    installed_files: list[str] = []
    if os.name == "nt":
        for stale in ("hermclaw.cmd", "hermclaw.bat", "hermclaw.ps1"):
            stale_path = target_bin / stale
            if stale_path.exists():
                stale_path.unlink(missing_ok=True)

        if chosen_exe is not None and chosen_exe.exists() and chosen_exe.suffix.lower() == ".exe":
            dest_exe = target_bin / "hermclaw.exe"
            if _norm_dir(chosen_exe.parent) != _norm_dir(target_bin) or chosen_exe.name.lower() != "hermclaw.exe":
                shutil.copy2(chosen_exe, dest_exe)
            installed_files.append(str(dest_exe))
        else:
            cmd_path = target_bin / "hermclaw.cmd"
            cmd_path.write_text(
                f'@echo off\r\n"{chosen_py}" -m hermclaw.cli %*\r\n',
                encoding="utf-8",
            )
            ps1_path = target_bin / "hermclaw.ps1"
            ps1_path.write_text(
                f'& "{chosen_py}" -m hermclaw.cli @args\r\nexit $LASTEXITCODE\r\n',
                encoding="utf-8",
            )
            installed_files.extend([str(cmd_path), str(ps1_path)])

        path_updated = _ensure_windows_user_path(target_bin) if update_path else False
        on_current_path = is_dir_on_path(target_bin, os.environ.get("PATH"))
    else:
        dest = target_bin / "hermclaw"
        if chosen_exe is not None and chosen_exe.exists():
            if dest.exists() or dest.is_symlink():
                dest.unlink()
            dest.symlink_to(chosen_exe)
        else:
            dest.write_text(f'#!/usr/bin/env sh\nexec "{chosen_py}" -m hermclaw.cli "$@"\n', encoding="utf-8")
            mode = dest.stat().st_mode
            dest.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        installed_files.append(str(dest))
        path_updated = False
        on_current_path = is_dir_on_path(target_bin, os.environ.get("PATH"))

    return {
        "ok": True,
        "bin_dir": str(target_bin),
        "installed": installed_files,
        "source_executable": str(chosen_exe) if chosen_exe else None,
        "python_executable": str(chosen_py),
        "path_updated": path_updated,
        "on_current_path": on_current_path,
    }
