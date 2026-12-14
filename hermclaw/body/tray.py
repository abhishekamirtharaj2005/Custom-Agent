"""Desktop System Tray presence & global hotkeys for Hermclaw.

Provides a lightweight native Windows taskbar tray icon (via `ctypes` Win32
`Shell_NotifyIconW` + `RegisterHotKey` with zero extra dependencies) and an
optional `pystray` path on macOS/Linux.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import webbrowser
from typing import Any, Callable, Optional

import httpx
import structlog

from hermclaw.config import hermclaw_home

logger = structlog.get_logger(__name__)

_CMD_OPEN_DASHBOARD = 1001
_CMD_TOGGLE_VOICE = 1002
_CMD_STOP_SERVER_AND_EXIT = 1003
_CMD_EXIT_TRAY = 1004

_HOTKEY_OPEN_DASHBOARD = 1  # Alt + Shift + H
_HOTKEY_TOGGLE_VOICE = 2    # Alt + Shift + V


def build_dashboard_url(*, host: str = "127.0.0.1", port: int = 18790, token: Optional[str] = None) -> str:
    """Build the authenticated loopback URL for the Hermclaw Web Dashboard."""
    connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    base = f"http://{connect_host}:{int(port)}"
    clean_tok = (token or "").strip()
    return f"{base}/#token={clean_tok}" if clean_tok else base


def resolve_hotkey_bindings() -> list[dict[str, str]]:
    """Return documented desktop global hotkeys bound by the tray runner."""
    return [
        {"id": "open_dashboard", "keys": "Alt+Shift+H", "description": "Open Hermclaw Dashboard in browser"},
        {"id": "toggle_voice", "keys": "Alt+Shift+V", "description": "Toggle hands-free Jarvis voice assistant"},
    ]


def create_tray_icon_file(dest_path: Optional[Path] = None) -> Path:
    """Generate a multi-size Hermclaw `.ico` badge file using Pillow."""
    from PIL import Image, ImageDraw

    target = dest_path or (hermclaw_home() / "tray_icon.ico")
    target.parent.mkdir(parents=True, exist_ok=True)

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Deep navy circular badge with warm coral-orange outer ring and inner claw spark
    draw.ellipse((2, 2, 61, 61), fill=(15, 23, 42, 255), outline=(249, 115, 22, 255), width=4)
    draw.ellipse((15, 15, 48, 48), fill=(30, 41, 59, 255), outline=(56, 189, 248, 255), width=3)
    draw.polygon([(24, 42), (32, 20), (40, 42), (32, 35)], fill=(249, 115, 22, 255))
    img.save(str(target), format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
    return target


def toggle_jarvis_voice_via_api(*, host: str = "127.0.0.1", port: int = 18790, token: Optional[str] = None) -> dict[str, Any]:
    """Query local Dashboard voice assistant status and toggle it on/off cleanly."""
    connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    base = f"http://{connect_host}:{int(port)}"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with httpx.Client(timeout=4.0, headers=headers) as client:
            st_resp = client.get(f"{base}/api/voice/assistant/status")
            if st_resp.status_code != 200:
                return {"ok": False, "error": f"Dashboard HTTP {st_resp.status_code}"}
            running = bool(st_resp.json().get("running"))
            endpoint = "/api/voice/assistant/stop" if running else "/api/voice/assistant/start"
            act_resp = client.post(f"{base}{endpoint}", json={})
            if act_resp.status_code >= 400:
                detail = act_resp.json().get("detail") if "application/json" in act_resp.headers.get("content-type", "") else act_resp.text
                return {"ok": False, "error": str(detail or f"HTTP {act_resp.status_code}")}
            return act_resp.json()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class HermclawTrayRunner:
    """Manages a desktop system tray icon and hotkey listener for Hermclaw."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 18790,
        token: Optional[str] = None,
        on_open_dashboard: Optional[Callable[[], None]] = None,
        on_toggle_voice: Optional[Callable[[], Any]] = None,
        on_stop_server: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.token = token
        self._on_open_dashboard = on_open_dashboard or self._default_open_dashboard
        self._on_toggle_voice = on_toggle_voice or self._default_toggle_voice
        self._on_stop_server = on_stop_server or self._default_stop_server
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._hwnd: Optional[int] = None
        self._pystray_icon: Optional[Any] = None

    def _default_open_dashboard(self) -> None:
        webbrowser.open(build_dashboard_url(host=self.host, port=self.port, token=self.token))

    def _default_toggle_voice(self) -> dict[str, Any]:
        res = toggle_jarvis_voice_via_api(host=self.host, port=self.port, token=self.token)
        if not res.get("ok"):
            logger.info("tray.voice_toggle_notice", detail=res.get("error", "unavailable"))
        return res

    def _default_stop_server(self) -> None:
        from hermclaw.autostart import stop_hermclaw_on_port

        stop_hermclaw_on_port(self.port, host="127.0.0.1" if self.host in ("0.0.0.0", "::", "") else self.host)

    def handle_command(self, cmd_id: int) -> None:
        """Dispatch a menu item or hotkey action synchronously."""
        if cmd_id == _CMD_OPEN_DASHBOARD:
            self._on_open_dashboard()
        elif cmd_id == _CMD_TOGGLE_VOICE:
            self._on_toggle_voice()
        elif cmd_id == _CMD_STOP_SERVER_AND_EXIT:
            try:
                self._on_stop_server()
            finally:
                self.stop()
        elif cmd_id == _CMD_EXIT_TRAY:
            self.stop()

    def start_in_thread(self) -> threading.Thread:
        """Launch the tray event loop in a background daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop_event.clear()
        self._thread = threading.Thread(target=self.run_blocking, name="hermclaw-tray", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        """Signal the running tray event loop to shut down cleanly."""
        self._stop_event.set()
        if os.name == "nt" and self._hwnd:
            try:
                import ctypes

                ctypes.windll.user32.PostMessageW(self._hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass
        if self._pystray_icon is not None:
            try:
                self._pystray_icon.stop()
            except Exception:
                pass

    def run_blocking(self) -> None:
        """Run the platform tray message loop until stopped."""
        if os.name == "nt":
            self._run_windows_tray()
            return
        self._run_pystray_fallback()

    def _run_pystray_fallback(self) -> None:
        try:
            import pystray  # type: ignore[import-not-found]
            from PIL import Image
        except ImportError:
            logger.info("tray.unavailable", platform=sys.platform, reason="Install pystray on non-Windows OS")
            return

        icon_path = create_tray_icon_file()
        image = Image.open(icon_path)
        menu = pystray.Menu(
            pystray.MenuItem("Open HermClaw Dashboard", lambda *_a: self.handle_command(_CMD_OPEN_DASHBOARD)),
            pystray.MenuItem("Toggle Jarvis Voice Mode", lambda *_a: self.handle_command(_CMD_TOGGLE_VOICE)),
            pystray.MenuItem("Stop Server & Exit", lambda *_a: self.handle_command(_CMD_STOP_SERVER_AND_EXIT)),
            pystray.MenuItem("Exit Tray", lambda *_a: self.handle_command(_CMD_EXIT_TRAY)),
        )
        icon = pystray.Icon("HermClaw", image, "HermClaw Assistant", menu)
        self._pystray_icon = icon
        icon.run()

    def _run_windows_tray(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

        WM_DESTROY = 0x0002
        WM_CLOSE = 0x0010
        WM_COMMAND = 0x0111
        WM_HOTKEY = 0x0312
        WM_USER = 0x0400
        WM_TRAYICON = WM_USER + 20
        WM_LBUTTONDBLCLK = 0x0203
        WM_RBUTTONUP = 0x0205

        NIM_ADD = 0x00000000
        NIM_DELETE = 0x00000002
        NIF_MESSAGE = 0x00000001
        NIF_ICON = 0x00000002
        NIF_TIP = 0x00000004
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        LR_DEFAULTSIZE = 0x00000040
        MF_STRING = 0x00000000
        MF_SEPARATOR = 0x00000800
        TPM_LEFTALIGN = 0x0000
        TPM_BOTTOMALIGN = 0x0020
        MOD_ALT = 0x0001
        MOD_SHIFT = 0x0004
        VK_H = 0x48
        VK_V = 0x56

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
            ]

        icon_path = create_tray_icon_file()
        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"HermclawTrayWindow_{os.getpid()}"

        def _show_menu(hwnd: int) -> None:
            hmenu = user32.CreatePopupMenu()
            try:
                user32.AppendMenuW(hmenu, MF_STRING, _CMD_OPEN_DASHBOARD, "Open Dashboard (Alt+Shift+H)")
                user32.AppendMenuW(hmenu, MF_STRING, _CMD_TOGGLE_VOICE, "Toggle Jarvis Voice (Alt+Shift+V)")
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(hmenu, MF_STRING, _CMD_STOP_SERVER_AND_EXIT, "Stop HermClaw Server & Exit")
                user32.AppendMenuW(hmenu, MF_STRING, _CMD_EXIT_TRAY, "Exit Tray")
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                user32.TrackPopupMenu(hmenu, TPM_LEFTALIGN | TPM_BOTTOMALIGN, pt.x, pt.y, 0, hwnd, None)
                user32.PostMessageW(hwnd, 0, 0, 0)
            finally:
                user32.DestroyMenu(hmenu)

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_TRAYICON:
                if lparam == WM_LBUTTONDBLCLK:
                    self.handle_command(_CMD_OPEN_DASHBOARD)
                elif lparam == WM_RBUTTONUP:
                    _show_menu(hwnd)
                return 0
            if msg == WM_COMMAND:
                self.handle_command(int(wparam) & 0xFFFF)
                return 0
            if msg == WM_HOTKEY:
                if int(wparam) == _HOTKEY_OPEN_DASHBOARD:
                    self.handle_command(_CMD_OPEN_DASHBOARD)
                elif int(wparam) == _HOTKEY_TOGGLE_VOICE:
                    self.handle_command(_CMD_TOGGLE_VOICE)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wnd_proc_cb = WNDPROC(_wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = wnd_proc_cb
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, class_name, "HermClaw Tray", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            logger.warning("tray.create_window_failed")
            return
        self._hwnd = hwnd

        hicon = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = hicon or user32.LoadIconW(None, 32512)
        nid.szTip = "HermClaw AI Assistant (Alt+Shift+H)"
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

        user32.RegisterHotKey(hwnd, _HOTKEY_OPEN_DASHBOARD, MOD_ALT | MOD_SHIFT, VK_H)
        user32.RegisterHotKey(hwnd, _HOTKEY_TOGGLE_VOICE, MOD_ALT | MOD_SHIFT, VK_V)

        msg = wintypes.MSG()
        try:
            while not self._stop_event.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnregisterHotKey(hwnd, _HOTKEY_OPEN_DASHBOARD)
            user32.UnregisterHotKey(hwnd, _HOTKEY_TOGGLE_VOICE)
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._hwnd = None
            user32.UnregisterClassW(class_name, hinst)
