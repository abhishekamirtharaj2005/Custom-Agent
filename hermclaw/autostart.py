"""Cross-platform auto-start on login manager and background launcher for Hermclaw."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import time
from typing import Any, Optional

from hermclaw.cli_installer import resolve_hermclaw_executable
from hermclaw.config import default_config_path, hermclaw_home

_WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_WIN_VALUE_NAME = "Hermclaw"
_MAC_PLIST_LABEL = "com.hermclaw.agent"
_LINUX_DESKTOP_NAME = "hermclaw.desktop"
_SAFE_PROFILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _clean_mode(mode: Optional[str]) -> str:
    val = str(mode or "dashboard").strip().lower()
    if val not in ("dashboard", "serve"):
        raise ValueError("Auto-start mode must be 'dashboard' or 'serve'.")
    return val


def _clean_profile(profile: Optional[str]) -> str:
    val = str(profile or "default").strip()
    if not _SAFE_PROFILE_RE.match(val):
        raise ValueError("Profile name may only contain letters, digits, '.', '_', or '-'.")
    return val


def _platform_name() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def resolve_background_python() -> Path:
    """Return pythonw.exe (windowless) on Windows when available, otherwise python interpreter."""
    _exe, py_exe = resolve_hermclaw_executable()
    if os.name == "nt":
        pyw = py_exe.parent / "pythonw.exe"
        if pyw.exists():
            return pyw
    return py_exe


def build_autostart_argv(
    *,
    mode: str = "dashboard",
    profile: str = "default",
    config_path: Optional[Path] = None,
) -> list[str]:
    clean_mode = _clean_mode(mode)
    clean_profile = _clean_profile(profile)
    py_exe = resolve_background_python()
    argv = [
        str(py_exe),
        "-m",
        "hermclaw.autostart",
        "--run",
        "--mode",
        clean_mode,
        "--profile",
        clean_profile,
    ]
    if config_path is not None:
        cfg_resolved = Path(config_path).expanduser().resolve()
        if cfg_resolved != default_config_path().resolve():
            argv.extend(["--config", str(cfg_resolved)])
    return argv


def build_autostart_command(
    *,
    mode: str = "dashboard",
    profile: str = "default",
    config_path: Optional[Path] = None,
) -> str:
    argv = build_autostart_argv(mode=mode, profile=profile, config_path=config_path)
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def _extract_mode_from_command(cmd: Optional[str]) -> str:
    txt = str(cmd or "")
    m = re.search(r"--mode\s+(dashboard|serve)\b", txt)
    if m:
        return m.group(1)
    return "dashboard"


# ---------------------------------------------------------------------------
# OS backends (isolated for clean unit testing)
# ---------------------------------------------------------------------------


def _win_read_run_value() -> Optional[str]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _WIN_VALUE_NAME)
            return str(val) if val else None
    except FileNotFoundError:
        return None
    except OSError:
        return None


def _win_write_run_value(command: str) -> None:
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        _WIN_RUN_KEY,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_CREATE_SUB_KEY,
    ) as key:
        winreg.SetValueEx(key, _WIN_VALUE_NAME, 0, winreg.REG_SZ, command)


def _win_delete_run_value() -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _WIN_VALUE_NAME)
    except FileNotFoundError:
        pass


def _render_linux_desktop(command: str) -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Hermclaw\n"
        "Comment=Start Hermclaw Web Dashboard and messaging channels on login\n"
        f"Exec={command}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def _render_macos_plist(argv: list[str], log_path: Path) -> str:
    import plistlib

    payload = {
        "Label": _MAC_PLIST_LABEL,
        "ProgramArguments": argv,
        "RunAtLoad": True,
        "KeepAlive": False,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    return plistlib.dumps(payload).decode("utf-8")


def get_autostart_status(*, target_dir: Optional[Path] = None) -> dict[str, Any]:
    """Return current OS auto-start enabled state, mode, command, and backend metadata."""
    plat = _platform_name()
    log_path = hermclaw_home() / "logs" / "autostart.log"

    if plat == "windows":
        cmd = _win_read_run_value()
        return {
            "enabled": bool(cmd),
            "platform": "windows",
            "mechanism": "Windows Registry (HKCU Run)",
            "mode": _extract_mode_from_command(cmd),
            "command": cmd,
            "target_path": f"HKCU\\{_WIN_RUN_KEY}\\{_WIN_VALUE_NAME}",
            "log_path": str(log_path),
            "running": _is_tcp_port_open("127.0.0.1", 18790 if _extract_mode_from_command(cmd) == "dashboard" else 18789) if cmd else False,
        }

    if plat == "macos":
        plist_dir = Path(target_dir) if target_dir is not None else (Path.home() / "Library" / "LaunchAgents")
        plist_path = plist_dir / f"{_MAC_PLIST_LABEL}.plist"
        enabled = plist_path.exists()
        cmd = None
        if enabled:
            try:
                import plistlib

                parsed = plistlib.loads(plist_path.read_bytes())
                args = parsed.get("ProgramArguments") or []
                cmd = shlex.join([str(a) for a in args]) if args else None
            except Exception:
                cmd = str(plist_path)
        return {
            "enabled": enabled,
            "platform": "macos",
            "mechanism": "macOS LaunchAgent",
            "mode": _extract_mode_from_command(cmd),
            "command": cmd,
            "target_path": str(plist_path),
            "log_path": str(log_path),
        }

    autostart_dir = Path(target_dir) if target_dir is not None else (Path.home() / ".config" / "autostart")
    desktop_path = autostart_dir / _LINUX_DESKTOP_NAME
    enabled = desktop_path.exists()
    cmd = None
    if enabled:
        try:
            for line in desktop_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("Exec="):
                    cmd = line.partition("=")[2].strip()
                    break
        except Exception:
            cmd = str(desktop_path)
    return {
        "enabled": enabled,
        "platform": "linux",
        "mechanism": "Linux XDG Autostart",
        "mode": _extract_mode_from_command(cmd),
        "command": cmd,
        "target_path": str(desktop_path),
        "log_path": str(log_path),
    }


def set_autostart_enabled(
    enabled: bool,
    *,
    mode: str = "dashboard",
    profile: str = "default",
    config_path: Optional[Path] = None,
    target_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Enable or disable OS auto-start when the user signs in / laptop turns on."""
    clean_mode = _clean_mode(mode)
    clean_profile = _clean_profile(profile)
    plat = _platform_name()
    log_path = hermclaw_home() / "logs" / "autostart.log"

    if plat == "windows":
        if enabled:
            cmd = build_autostart_command(mode=clean_mode, profile=clean_profile, config_path=config_path)
            _win_write_run_value(cmd)
        else:
            _win_delete_run_value()
        res = get_autostart_status(target_dir=target_dir)
        if enabled and clean_mode == "serve" and _is_tcp_port_open("127.0.0.1", 18789):
            res["warning"] = (
                "Port 18789 is currently in use by another process (for example OpenClaw). "
                "Recommended: choose 'Dashboard + Channels (Background)' or Hermclaw will fall back to it on boot."
            )
        res["ok"] = True
        return res

    if plat == "macos":
        plist_dir = Path(target_dir) if target_dir is not None else (Path.home() / "Library" / "LaunchAgents")
        plist_path = plist_dir / f"{_MAC_PLIST_LABEL}.plist"
        if enabled:
            plist_dir.mkdir(parents=True, exist_ok=True)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            argv = build_autostart_argv(mode=clean_mode, profile=clean_profile, config_path=config_path)
            plist_path.write_text(_render_macos_plist(argv, log_path), encoding="utf-8")
            if target_dir is None:
                try:
                    subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=False, timeout=5)
                except Exception:
                    pass
        else:
            if plist_path.exists():
                if target_dir is None:
                    try:
                        subprocess.run(["launchctl", "unload", "-w", str(plist_path)], check=False, timeout=5)
                    except Exception:
                        pass
                plist_path.unlink(missing_ok=True)
        res = get_autostart_status(target_dir=target_dir)
        res["ok"] = True
        return res

    autostart_dir = Path(target_dir) if target_dir is not None else (Path.home() / ".config" / "autostart")
    desktop_path = autostart_dir / _LINUX_DESKTOP_NAME
    if enabled:
        autostart_dir.mkdir(parents=True, exist_ok=True)
        cmd = build_autostart_command(mode=clean_mode, profile=clean_profile, config_path=config_path)
        desktop_path.write_text(_render_linux_desktop(cmd), encoding="utf-8")
    else:
        desktop_path.unlink(missing_ok=True)
    res = get_autostart_status(target_dir=target_dir)
    res["ok"] = True
    return res


def _is_tcp_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_background_entrypoint(mode: str, profile: str, config_path: Optional[str]) -> int:
    home = hermclaw_home()
    home.mkdir(parents=True, exist_ok=True)
    log_dir = home / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "autostart.log"

    os.chdir(str(home))
    fh = log_file.open("a", encoding="utf-8", errors="replace", buffering=1)
    try:
        devnull = open(os.devnull, "r", encoding="utf-8")
        sys.stdin = devnull
    except Exception:
        devnull = None
    prev_out, prev_err = sys.stdout, sys.stderr
    sys.stdout = fh
    sys.stderr = fh
    os.environ["HERMCLAW_AUTOSTART_QUIET"] = "1"
    fh.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] Hermclaw auto-start launching mode={mode} profile={profile}\n")

    try:
        launch_mode = mode
        if launch_mode == "serve":
            gw_port = 18789
            try:
                from hermclaw.config import load_config

                cfg_p = Path(config_path) if config_path else default_config_path()
                cfg_res = load_config(cfg_p)
                if cfg_res.config is not None:
                    gw_port = int(cfg_res.config.body.gateway.port)
            except Exception:
                pass
            if _is_tcp_port_open("127.0.0.1", gw_port):
                fh.write(
                    f"[autostart] Gateway port {gw_port} is already occupied by another service; "
                    "falling back to 'dashboard --no-open-browser' on port 18790.\n"
                )
                launch_mode = "dashboard"

        if launch_mode == "dashboard" and _is_tcp_port_open("127.0.0.1", 18790):
            fh.write("[autostart] Dashboard is already running on 127.0.0.1:18790; exiting duplicate starter.\n")
            return 0

        argv = ["hermclaw", "--profile", profile]
        if config_path:
            argv.extend(["--config", config_path])
        if launch_mode == "serve":
            argv.append("serve")
        else:
            argv.extend(["dashboard", "--no-open-browser"])

        sys.argv = argv
        from hermclaw.cli import main_entrypoint

        main_entrypoint()
        return 0
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 0
        fh.write(f"[autostart] Exited cleanly with code={code}\n")
        return code
    except Exception as exc:
        import traceback

        fh.write(f"[autostart] Failed: {exc}\n{traceback.format_exc()}\n")
        return 1
    finally:
        sys.stdout = prev_out
        sys.stderr = prev_err
        fh.close()
        if devnull is not None:
            devnull.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Hermclaw background auto-start runner")
    parser.add_argument("--run", action="store_true", help="Launch Hermclaw in background")
    parser.add_argument("--mode", default="dashboard", choices=("dashboard", "serve"))
    parser.add_argument("--profile", default="default")
    parser.add_argument("--config", default=None)
    args = parser.parse_args()
    if args.run:
        raise SystemExit(_run_background_entrypoint(args.mode, args.profile, args.config))


if __name__ == "__main__":
    main()
