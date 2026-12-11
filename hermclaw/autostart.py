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


def _connect_host(host: str) -> str:
    clean = str(host or "").strip()
    if not clean or clean in ("0.0.0.0", "::", "[::]"):
        return "127.0.0.1"
    return clean


def is_hermclaw_dashboard_running(host: str = "127.0.0.1", port: int = 18790, timeout: float = 1.0) -> bool:
    """Return True if a live Hermclaw Web Dashboard is responding on host:port."""
    import json
    import urllib.error
    import urllib.request

    target = _connect_host(host)
    if not _is_tcp_port_open(target, port, timeout=min(timeout, 0.35)):
        return False
    url = f"http://{target}:{port}/api/auth/status"
    try:
        req = urllib.request.Request(url, method="GET")
        # Always bypass system/IDE HTTP proxies for loopback health probes.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return isinstance(data, dict) and "auth_required" in data
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _find_listening_pids(port: int) -> list[int]:
    """Return PIDs currently listening on TCP port (best-effort cross-platform)."""
    pids: list[int] = []
    seen: set[int] = set()
    self_pid = os.getpid()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["netstat", "-ano", "-p", "tcp"],
                text=True,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                timeout=4.0,
            )
            port_suffix = f":{int(port)}"
            for line in out.splitlines():
                parts = line.split()
                if len(parts) < 5 or parts[0].upper() != "TCP":
                    continue
                local_addr, state, pid_str = parts[1], parts[3].upper(), parts[4]
                if state != "LISTENING" or not local_addr.endswith(port_suffix):
                    continue
                if pid_str.isdigit():
                    pid = int(pid_str)
                    if pid > 0 and pid != self_pid and pid not in seen:
                        seen.add(pid)
                        pids.append(pid)
        except Exception:
            return []
        return pids

    try:
        out = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=4.0,
        )
        for line in out.splitlines():
            s = line.strip()
            if s.isdigit():
                pid = int(s)
                if pid > 0 and pid != self_pid and pid not in seen:
                    seen.add(pid)
                    pids.append(pid)
    except Exception:
        return []
    return pids


def _get_process_cmdline(pid: int) -> str:
    """Return the process command line for *pid*, or empty string if unavailable."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}').CommandLine",
                ],
                text=True,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                timeout=4.0,
            )
            return out.strip()
        except Exception:
            return ""
    try:
        cmdline_file = Path(f"/proc/{int(pid)}/cmdline")
        if cmdline_file.exists():
            raw = cmdline_file.read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace")
            return raw.strip()
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(int(pid)), "-o", "args="],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
        )
        return out.strip()
    except Exception:
        return ""


def _terminate_pid(pid: int) -> bool:
    """Terminate *pid* (and its child tree on Windows)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True,
                text=True,
                creationflags=flags,
                timeout=5.0,
            )
            return res.returncode == 0
        except Exception:
            return False
    import signal

    try:
        os.kill(int(pid), signal.SIGTERM)
        return True
    except OSError:
        return False


def stop_hermclaw_on_port(
    port: int = 18790,
    *,
    host: str = "127.0.0.1",
    wait_timeout: float = 5.0,
) -> dict[str, Any]:
    """Stop a running Hermclaw process listening on *port* without touching unrelated apps."""
    target = _connect_host(host)
    if not _is_tcp_port_open(target, port, timeout=0.3):
        return {"stopped": False, "was_running": False, "pids": [], "error": None}

    is_hermclaw_http = is_hermclaw_dashboard_running(target, port, timeout=0.8)
    pids = _find_listening_pids(port)
    if not pids:
        return {
            "stopped": False,
            "was_running": True,
            "pids": [],
            "error": f"Port {port} is open, but could not identify the owning process PID.",
        }

    verified_pids: list[int] = []
    for pid in pids:
        cmd = _get_process_cmdline(pid)
        if "hermclaw" in cmd.lower() or (not cmd and is_hermclaw_http):
            verified_pids.append(pid)
        else:
            return {
                "stopped": False,
                "was_running": True,
                "pids": [],
                "error": f"Port {port} is used by another application (PID {pid}), not Hermclaw.",
            }

    killed: list[int] = []
    for pid in verified_pids:
        if _terminate_pid(pid):
            killed.append(pid)

    deadline = time.time() + max(0.5, float(wait_timeout))
    while time.time() < deadline:
        if not _is_tcp_port_open(target, port, timeout=0.2):
            return {"stopped": True, "was_running": True, "pids": killed, "error": None}
        time.sleep(0.15)

    return {
        "stopped": False,
        "was_running": True,
        "pids": killed,
        "error": f"Sent stop signal to PID(s) {killed}, but port {port} is still closing.",
    }


def start_background_dashboard(
    *,
    mode: str = "dashboard",
    profile: str = "default",
    config_path: Optional[Path] = None,
    host: str = "127.0.0.1",
    port: int = 18790,
    wait_timeout: float = 12.0,
) -> dict[str, Any]:
    """Spawn Hermclaw dashboard in the background via autostart runner and wait until ready."""
    target = _connect_host(host)
    argv = build_autostart_argv(mode=mode, profile=profile, config_path=config_path)
    if host != "127.0.0.1":
        argv.extend(["--host", str(host)])
    if int(port) != 18790:
        argv.extend(["--port", str(int(port))])
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        base_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        try:
            proc = subprocess.Popen(argv, creationflags=(base_flags | breakaway), **popen_kwargs)
        except OSError:
            proc = subprocess.Popen(argv, creationflags=base_flags, **popen_kwargs)
    else:
        popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **popen_kwargs)

    deadline = time.time() + max(1.0, float(wait_timeout))
    ready = False
    while time.time() < deadline:
        if is_hermclaw_dashboard_running(target, port, timeout=0.6):
            ready = True
            break
        time.sleep(0.25)

    return {
        "started": True,
        "pid": proc.pid,
        "ready": ready,
        "url": f"http://{target}:{port}",
    }


def _run_background_entrypoint(
    mode: str,
    profile: str,
    config_path: Optional[str],
    *,
    host: str = "127.0.0.1",
    port: int = 18790,
) -> int:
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
                    f"falling back to 'dashboard --no-open-browser' on port {int(port)}.\n"
                )
                launch_mode = "dashboard"

        target_host = _connect_host(host)
        if launch_mode == "dashboard" and _is_tcp_port_open(target_host, int(port)):
            fh.write(f"[autostart] Dashboard is already running on {target_host}:{int(port)}; exiting duplicate starter.\n")
            return 0

        argv = ["hermclaw", "--profile", profile]
        if config_path:
            argv.extend(["--config", config_path])
        if launch_mode == "serve":
            argv.append("serve")
        else:
            argv.extend(["dashboard", "--no-open-browser"])
            if host != "127.0.0.1":
                argv.extend(["--host", str(host)])
            if int(port) != 18790:
                argv.extend(["--port", str(int(port))])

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
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18790)
    args = parser.parse_args()
    if args.run:
        raise SystemExit(
            _run_background_entrypoint(args.mode, args.profile, args.config, host=args.host, port=args.port)
        )


if __name__ == "__main__":
    main()
