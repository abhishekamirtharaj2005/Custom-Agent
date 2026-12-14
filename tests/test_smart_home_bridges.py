"""Tests for real LAN Smart-Home Bridges: Hue N-UPnP/SSDP/pairing/hex colors, Sonos UPnP/SOAP, and Bluetooth CLI."""

from __future__ import annotations

from typing import Any

import pytest

from hermclaw.brain.parallel_exec import is_call_read_only
from hermclaw.tools.protocol_tools import BluetoothTool, PhilipsHueTool, SonosTool
from hermclaw.tools.smart_home_bridges import (
    hex_to_hue_sat,
    parse_sonos_didl_titles,
    run_bluetooth_cli,
)


def test_hex_to_hue_sat_and_read_only_classification():
    red = hex_to_hue_sat("#FF0000")
    assert red is not None
    assert red["hue"] == 0 and red["sat"] == 254 and red["bri"] == 254

    short_blue = hex_to_hue_sat("#00F")
    assert short_blue is not None
    assert short_blue["sat"] == 254
    assert 40000 <= short_blue["hue"] <= 46000

    assert hex_to_hue_sat("not_hex") is None

    assert is_call_read_only("openhue", {"action": "discover_bridge"}) is True
    assert is_call_read_only("openhue", {"action": "set_color"}) is False
    assert is_call_read_only("sonos", {"action": "get_state"}) is True
    assert is_call_read_only("sonos", {"action": "volume"}) is False
    assert is_call_read_only("blucli", {"action": "list_devices"}) is True
    assert is_call_read_only("blucli", {"action": "connect"}) is False


@pytest.mark.asyncio
async def test_hue_discover_pair_name_resolution_and_hex_color(monkeypatch):
    for env_key in ("HUE_BRIDGE_IP", "HUE_API_KEY"):
        monkeypatch.setenv(env_key, "")
        monkeypatch.delenv(env_key, raising=False)
    tool = PhilipsHueTool()

    # 1. Discover bridge (mock N-UPnP + empty SSDP)
    async def _fake_discover(timeout: float = 2.0):
        return [{"ip": "192.168.1.50", "id": "001788fffe000001", "source": "nupnp"}]

    async def _fake_pair(bridge_ip: str, devicetype: str = "hermclaw#agent"):
        assert bridge_ip == "192.168.1.50"
        return {"ok": True, "username": "hue-api-user-123"}

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.discover_hue_bridges", _fake_discover)
    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.pair_hue_bridge", _fake_pair)

    disc = await tool.execute({"action": "discover_bridge"})
    assert disc.ok is True
    assert "192.168.1.50" in disc.output
    assert disc.metadata["simulated"] is False

    pair = await tool.execute({"action": "pair"})
    assert pair.ok is True
    assert "hue-api-user-123" in pair.output

    # 2. Live set_color with friendly name + hex code
    sent_calls: list[tuple[str, str, Any]] = []

    class _Resp:
        def __init__(self, payload: Any) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> Any:
            return self._payload

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def get(self, url: str):
            sent_calls.append(("GET", url, None))
            return _Resp({"1": {"name": "Living Room", "state": {"on": True, "bri": 200}}, "2": {"name": "Desk Lamp", "state": {"on": False, "bri": 100}}})

        async def put(self, url: str, json: Any = None):
            sent_calls.append(("PUT", url, json))
            return _Resp([{"success": True}])

    monkeypatch.setattr("hermclaw.tools.protocol_tools.httpx.AsyncClient", _FakeClient)

    res = await tool.execute({"action": "set_color", "light_id": "Desk Lamp", "color": "#FF5500"})
    assert res.ok is True
    assert "Light 2" in res.output
    put_call = next(c for c in sent_calls if c[0] == "PUT")
    assert put_call[1].endswith("/lights/2/state")
    assert put_call[2]["on"] is True
    assert "hue" in put_call[2] and "sat" in put_call[2]


@pytest.mark.asyncio
async def test_sonos_live_ssdp_soap_and_simulated_fallback(monkeypatch):
    monkeypatch.setenv("SONOS_HOST", "")
    monkeypatch.delenv("SONOS_HOST", raising=False)
    tool = SonosTool()

    # 1. Offline / no LAN speaker -> graceful [SIMULATED] fallback
    async def _empty_discover(timeout: float = 1.5):
        return []

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.discover_sonos_speakers", _empty_discover)
    sim = await tool.execute({"action": "discover"})
    assert sim.ok is True
    assert sim.metadata["simulated"] is True
    assert "[SIMULATED" in sim.output

    # 2. Live LAN Sonos speakers discovered + SOAP control & queue parsing
    speakers = [
        {"ip": "192.168.1.120", "room": "Studio", "model": "Sonos Era 100", "udn": "RINCON_AAA111"},
        {"ip": "192.168.1.121", "room": "Kitchen", "model": "Sonos One", "udn": "RINCON_BBB222"},
    ]

    async def _live_discover(timeout: float = 1.5):
        return speakers

    soap_calls: list[tuple[str, str, str]] = []

    async def _fake_soap(host: str, control_path: str, service_type: str, action: str, inner_xml: str = ""):
        soap_calls.append((host, action, inner_xml))
        if action == "GetTransportInfo":
            return {"CurrentTransportState": "PLAYING"}
        if action == "GetVolume":
            return {"CurrentVolume": "42"}
        if action == "Browse":
            return {
                "Result": "&lt;DIDL-Lite&gt;&lt;item&gt;&lt;dc:title&gt;Blue Train&lt;/dc:title&gt;&lt;/item&gt;"
                "&lt;item&gt;&lt;dc:title&gt;So What&lt;/dc:title&gt;&lt;/item&gt;&lt;/DIDL-Lite&gt;"
            }
        return {}

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.discover_sonos_speakers", _live_discover)
    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.send_sonos_soap", _fake_soap)

    disc = await tool.execute({"action": "discover"})
    assert disc.ok is True
    assert disc.metadata["simulated"] is False
    assert "Studio" in disc.output and "192.168.1.120" in disc.output

    st = await tool.execute({"action": "get_state", "speaker": "Studio"})
    assert st.ok is True
    assert "PLAYING" in st.output and "42%" in st.output

    vol = await tool.execute({"action": "volume", "speaker": "Studio", "volume": 55})
    assert vol.ok is True
    assert ("192.168.1.120", "SetVolume", "<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredVolume>55</DesiredVolume>") in soap_calls

    q = await tool.execute({"action": "get_queue", "speaker": "192.168.1.120"})
    assert q.ok is True
    assert "Blue Train" in q.output and "So What" in q.output

    grp = await tool.execute({"action": "group", "speaker": "Kitchen", "group_with": "Studio"})
    assert grp.ok is True
    assert any(c[0] == "192.168.1.121" and "x-rincon:RINCON_AAA111" in c[2] for c in soap_calls)

    assert parse_sonos_didl_titles("<DIDL-Lite><item><title>Track 1</title></item></DIDL-Lite>") == ["Track 1"]


@pytest.mark.asyncio
async def test_bluetooth_cross_platform_cli_helper(monkeypatch):
    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.platform.system", lambda: "Linux")
    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.shutil.which", lambda cmd: "/usr/bin/bluetoothctl" if cmd == "bluetoothctl" else None)

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"Device AA:BB:CC:DD:EE:FF Sony WH-1000XM5", b""

    async def _fake_exec(*cmd, **kwargs):
        assert cmd[:2] == ("bluetoothctl", "devices")
        return _FakeProc()

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.asyncio.create_subprocess_exec", _fake_exec)
    res = await run_bluetooth_cli("list_devices")
    assert res is not None and res["ok"] is True
    assert res["backend"] == "bluetoothctl"
    assert "Sony WH-1000XM5" in res["output"]

    tool = BluetoothTool()
    tool_res = await tool.execute({"action": "list_devices"})
    assert tool_res.ok is True
    assert "Sony WH-1000XM5" in tool_res.output


@pytest.mark.asyncio
async def test_windows_bluetooth_pnp_bridge_and_injection_guard(monkeypatch):
    import json

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.platform.system", lambda: "Windows")
    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.shutil.which", lambda cmd: r"C:\Windows\System32\pnputil.exe" if cmd == "pnputil" else None)

    sample_devs = [
        {"FriendlyName": "Intel(R) Wireless Bluetooth(R)", "Status": "OK", "InstanceId": r"USB\VID_8087&PID_0032\5&1234"},
        {"FriendlyName": "Pixel Buds Pro", "Status": "OK", "InstanceId": r"BTHENUM\DEV_AA1122334455\7&9876"},
    ]

    class _FakeProc:
        def __init__(self, rc: int, out: bytes, err: bytes = b"") -> None:
            self.returncode = rc
            self._out = out
            self._err = err

        async def communicate(self):
            return self._out, self._err

    async def _fake_exec(*cmd, **kwargs):
        if cmd[0] == "powershell":
            return _FakeProc(0, json.dumps(sample_devs).encode("utf-8"))
        if cmd[0] == "pnputil":
            return _FakeProc(0, b"Device enabled successfully.")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.asyncio.create_subprocess_exec", _fake_exec)

    # Reject unsafe shell metacharacters in device_id
    bad = await run_bluetooth_cli("connect", "dev; rm -rf /")
    assert bad is not None and bad["ok"] is False

    # Real Windows hardware discovery
    listed = await run_bluetooth_cli("list_devices")
    assert listed is not None and listed["ok"] is True
    assert listed["backend"] == "windows-bluetooth"
    assert "Pixel Buds Pro" in listed["output"]

    # Real device_info filtering
    info = await run_bluetooth_cli("device_info", "Pixel Buds")
    assert info is not None and info["ok"] is True and "BTHENUM" in info["output"]

    # Connect triggers real pnputil call with non-simulated metadata via BluetoothTool
    tool = BluetoothTool()
    conn = await tool.execute({"action": "connect", "device_id": "Pixel Buds"})
    assert conn.ok is True
    assert conn.metadata.get("simulated") is False
    assert conn.metadata.get("backend") == "windows-bluetooth"


@pytest.mark.asyncio
async def test_bluetooth_linux_headless_and_timeout_falls_back_cleanly(monkeypatch):
    import asyncio

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.platform.system", lambda: "Linux")
    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.shutil.which", lambda cmd: "/usr/bin/bluetoothctl" if cmd == "bluetoothctl" else None)

    class _NoCtrlProc:
        returncode = 1

        async def communicate(self):
            return b"No default controller available\n", b""

    async def _exec_no_ctrl(*_cmd, **_kwargs):
        return _NoCtrlProc()

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.asyncio.create_subprocess_exec", _exec_no_ctrl)
    assert await run_bluetooth_cli("list_devices") is None

    tool = BluetoothTool()
    sim_res = await tool.execute({"action": "list_devices"})
    assert sim_res.ok is True and sim_res.metadata.get("simulated") is True

    class _TimeoutProc:
        returncode = None

        def __init__(self) -> None:
            self.killed = False

        async def communicate(self):
            raise asyncio.TimeoutError()

        def kill(self) -> None:
            self.killed = True

        async def wait(self) -> int:
            return -9

    async def _exec_timeout(*_cmd, **_kwargs):
        return _TimeoutProc()

    monkeypatch.setattr("hermclaw.tools.smart_home_bridges.asyncio.create_subprocess_exec", _exec_timeout)
    assert await run_bluetooth_cli("connect", "WH-1000XM4") is None
    sim_conn = await tool.execute({"action": "connect", "device_id": "WH-1000XM4"})
    assert sim_conn.ok is True and "WH-1000XM4" in sim_conn.output
