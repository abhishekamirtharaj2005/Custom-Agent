"""Real Smart-Home & Peripheral Bridges: Hue SSDP/N-UPnP/Color, Sonos UPnP SOAP, and Bluetooth CLI.

Uses zero mandatory third-party packages (stdlib `socket`, `colorsys`, `xml.etree.ElementTree`,
and `httpx` which is already required) while gracefully falling back when hardware isn't on the LAN.
"""

from __future__ import annotations

import asyncio
import colorsys
import html
import ipaddress
import json
import platform
import re
import shutil
import socket
import time
import xml.etree.ElementTree as ET
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

SSDP_ADDR = ("239.255.255.250", 1900)


# ---------------------------------------------------------------------------
# Color Conversion (Hex -> Philips Hue HSV / hue+sat)
# ---------------------------------------------------------------------------


def hex_to_hue_sat(color_hex: str) -> Optional[dict[str, int]]:
    """Convert `#RRGGBB` or `RRGGBB` to Philips Hue API `{hue, sat, bri}`."""
    s = color_hex.strip().lstrip("#")
    if len(s) == 3 and re.fullmatch(r"[0-9a-fA-F]{3}", s):
        s = "".join(ch * 2 for ch in s)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return None
    r = int(s[0:2], 16) / 255.0
    g = int(s[2:4], 16) / 255.0
    b = int(s[4:6], 16) / 255.0
    h, sat, val = colorsys.rgb_to_hsv(r, g, b)
    return {
        "hue": int(round(h * 65535)),
        "sat": int(round(sat * 254)),
        "bri": max(1, int(round(val * 254))),
    }


# ---------------------------------------------------------------------------
# SSDP LAN Discovery
# ---------------------------------------------------------------------------


def ssdp_discover_sync(search_target: str, timeout: float = 1.5) -> list[dict[str, str]]:
    """Broadcast a single SSDP M-SEARCH packet on the LAN and collect unique responders."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 1\r\n"
        f"ST: {search_target}\r\n"
        "\r\n"
    ).encode("ascii")

    found: dict[str, dict[str, str]] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(0.3)
        sock.sendto(msg, SSDP_ADDR)
        deadline = time.monotonic() + max(0.2, timeout)

        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break

            ip = addr[0]
            headers: dict[str, str] = {}
            for line in data.decode("utf-8", errors="replace").splitlines()[1:]:
                if ":" in line:
                    k, _, v = line.partition(":")
                    headers[k.strip().lower()] = v.strip()

            location = headers.get("location", "")
            host_ip = urlparse(location).hostname or ip
            if host_ip not in found:
                found[host_ip] = {
                    "ip": host_ip,
                    "location": location,
                    "usn": headers.get("usn", ""),
                    "server": headers.get("server", ""),
                }
    except OSError:
        return []
    finally:
        sock.close()

    return list(found.values())


# ---------------------------------------------------------------------------
# Philips Hue Discovery & Pairing Helpers
# ---------------------------------------------------------------------------


async def discover_hue_bridges(timeout: float = 2.0) -> list[dict[str, str]]:
    """Discover Philips Hue Bridges via N-UPnP cloud endpoint + local SSDP."""
    bridges: dict[str, dict[str, str]] = {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get("https://discovery.meethue.com")
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    for item in data:
                        ip = str(item.get("internalipaddress") or "").strip()
                        if ip:
                            bridges[ip] = {
                                "ip": ip,
                                "id": str(item.get("id") or ""),
                                "source": "nupnp",
                            }
    except Exception:
        pass

    ssdp_hits = await asyncio.to_thread(ssdp_discover_sync, "urn:schemas-upnp-org:device:Basic:1", min(timeout, 1.5))
    for hit in ssdp_hits:
        srv = hit.get("server", "").lower()
        if "ipbridge" in srv or "hue" in hit.get("usn", "").lower():
            ip = hit["ip"]
            bridges.setdefault(ip, {"ip": ip, "id": hit.get("usn", ""), "source": "ssdp"})

    return list(bridges.values())


async def pair_hue_bridge(bridge_ip: str, devicetype: str = "hermclaw#agent") -> dict[str, Any]:
    """Request an API username from a Hue Bridge (requires pressing the physical Link button)."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(f"http://{bridge_ip}/api", json={"devicetype": devicetype})
            resp.raise_for_status()
            payload = resp.json()
        if isinstance(payload, list) and payload:
            first = payload[0]
            if "success" in first and "username" in first["success"]:
                return {"ok": True, "username": first["success"]["username"]}
            if "error" in first:
                desc = first["error"].get("description", "Bridge error")
                return {"ok": False, "error": f"Hue pairing failed: {desc}"}
        return {"ok": False, "error": "Unexpected Hue pairing response."}
    except Exception as exc:
        return {"ok": False, "error": f"Hue pairing request failed: {exc}"}


# ---------------------------------------------------------------------------
# Sonos Real LAN SSDP + UPnP/SOAP Client
# ---------------------------------------------------------------------------


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _extract_xml_fields(xml_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    root = ET.fromstring(xml_text)
    for elem in root.iter():
        name = _local_name(elem.tag)
        if elem.text and elem.text.strip():
            out.setdefault(name, elem.text.strip())
    return out


async def discover_sonos_speakers(timeout: float = 1.8) -> list[dict[str, str]]:
    """Discover Sonos speakers via SSDP `ZonePlayer:1` and query their UPnP room names."""
    hits = await asyncio.to_thread(ssdp_discover_sync, "urn:schemas-upnp-org:device:ZonePlayer:1", timeout)
    if not hits:
        return []

    speakers: list[dict[str, str]] = []
    async with httpx.AsyncClient(timeout=2.5, follow_redirects=False) as client:
        for hit in hits:
            ip = hit["ip"]
            try:
                ip_obj = ipaddress.ip_address(ip)
                if ip_obj.is_link_local:
                    continue
            except ValueError:
                continue
            loc = hit.get("location") or f"http://{ip}:1400/xml/device_description.xml"
            from urllib.parse import urlparse

            parsed_loc = urlparse(loc)
            if parsed_loc.scheme not in ("http", "https") or parsed_loc.hostname != ip:
                loc = f"http://{ip}:1400/xml/device_description.xml"
            room = f"Sonos ({ip})"
            model = "Sonos Speaker"
            udn = ""
            try:
                resp = await client.get(loc)
                if resp.status_code == 200 and resp.text.strip():
                    fields = _extract_xml_fields(resp.text)
                    room = fields.get("roomName") or fields.get("friendlyName") or room
                    model = fields.get("modelName") or model
                    udn = fields.get("UDN") or ""
                    if udn.startswith("uuid:"):
                        udn = udn[5:]
            except Exception:
                pass
            speakers.append({"ip": ip, "room": room, "model": model, "udn": udn})
    return speakers


async def send_sonos_soap(
    host: str,
    control_path: str,
    service_type: str,
    action: str,
    inner_xml: str = "",
) -> dict[str, str]:
    """Send a UPnP SOAP action to a Sonos speaker on port 1400 and parse response tags."""
    url = f"http://{host}:1400{control_path}"
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        f'<u:{action} xmlns:u="{service_type}">'
        f"{inner_xml}"
        f"</u:{action}>"
        "</s:Body>"
        "</s:Envelope>"
    )
    headers = {
        "Content-Type": 'text/xml; charset="utf-8"',
        "SOAPACTION": f'"{service_type}#{action}"',
    }
    async with httpx.AsyncClient(timeout=6.0) as client:
        resp = await client.post(url, content=envelope.encode("utf-8"), headers=headers)
        resp.raise_for_status()
        return _extract_xml_fields(resp.text)


def parse_sonos_didl_titles(didl_xml: str) -> list[str]:
    """Extract track/item titles from Sonos DIDL-Lite XML returned by ContentDirectory Browse."""
    if not didl_xml.strip():
        return []
    unescaped = html.unescape(didl_xml)
    titles: list[str] = []
    try:
        root = ET.fromstring(unescaped)
        for elem in root.iter():
            if _local_name(elem.tag).lower() == "title" and elem.text and elem.text.strip():
                titles.append(elem.text.strip())
        if titles:
            return titles
    except ET.ParseError:
        pass
    return [
        m.strip()
        for m in re.findall(
            r"<(?:[A-Za-z0-9_-]+:)?title\b[^>]*>([^<]+)</(?:[A-Za-z0-9_-]+:)?title>",
            unescaped,
            flags=re.IGNORECASE,
        )
        if m.strip()
    ]


# ---------------------------------------------------------------------------
# Cross-Platform Bluetooth CLI Bridge (`bluetoothctl` / `blueutil` / Win PnP)
# ---------------------------------------------------------------------------


_SAFE_BT_ID_RE = re.compile(r"^[A-Za-z0-9._:@\\() -]{1,128}$")


def _format_windows_bt_devices(devices: list[dict[str, Any]]) -> str:
    lines = ["📡 Windows Bluetooth Devices (Real Hardware):"]
    for idx, d in enumerate(devices, 1):
        name = str(d.get("FriendlyName") or "Bluetooth Device").strip()
        status = str(d.get("Status") or "Unknown").strip()
        inst = str(d.get("InstanceId") or "").strip()
        lines.append(f"{idx}. {name} — Status: {status}" + (f" [{inst}]" if inst else ""))
    return "\n".join(lines)


_NO_BT_HARDWARE_HINTS = (
    "no default controller",
    "bluetoothd",
    "org.bluez",
    "dbus",
    "not running",
    "failed to connect to",
    "no controller",
)


async def _run_bt_subprocess(*cmd: str, timeout: float = 10.0) -> tuple[Optional[int], str, str]:
    """Run a native Bluetooth CLI command safely; return (None, '', '') on timeout or OS error."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        return None, "", ""
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        kill = getattr(proc, "kill", None)
        if callable(kill):
            try:
                kill()
            except ProcessLookupError:
                pass
        wait = getattr(proc, "wait", None)
        if callable(wait):
            try:
                await asyncio.wait_for(wait(), timeout=2.0)
            except Exception:
                pass
        return None, "", ""
    except OSError:
        return None, "", ""
    out = (stdout or b"").decode(errors="replace").strip()
    err = (stderr or b"").decode(errors="replace").strip()
    return proc.returncode, out, err


async def run_bluetooth_cli(action: str, device_id: str = "") -> Optional[dict[str, Any]]:
    """Run native OS Bluetooth management bridge when present; return None to trigger fallback."""
    system = platform.system()
    clean_dev = (device_id or "").strip()
    if clean_dev and not _SAFE_BT_ID_RE.match(clean_dev):
        return {"ok": False, "backend": "bluetooth", "error": f"Invalid Bluetooth device identifier: {clean_dev!r}"}

    if system == "Windows":
        ps_list = (
            "$devs = @(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
            "Select-Object FriendlyName, Status, InstanceId); "
            "if ($devs.Count -eq 0) { '[]' } else { $devs | ConvertTo-Json -Compress }"
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "powershell", "-NoProfile", "-NonInteractive", "-Command", ps_list,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
            raw_json = (stdout or b"").decode(errors="replace").strip()
            parsed: Any = json.loads(raw_json) if raw_json else []
            devices = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        except Exception:
            devices = []

        if not devices:
            return None

        if action in ("scan", "list_devices"):
            return {"ok": True, "backend": "windows-bluetooth", "output": _format_windows_bt_devices(devices)}

        if action == "device_info":
            if clean_dev:
                matches = [
                    d for d in devices
                    if clean_dev.lower() in str(d.get("FriendlyName") or "").lower()
                    or clean_dev.lower() in str(d.get("InstanceId") or "").lower()
                ]
                if not matches:
                    return {
                        "ok": False,
                        "backend": "windows-bluetooth",
                        "error": f"Bluetooth device '{clean_dev}' not found among {len(devices)} Windows PnP entries.",
                    }
                return {"ok": True, "backend": "windows-bluetooth", "output": _format_windows_bt_devices(matches)}
            return {"ok": True, "backend": "windows-bluetooth", "output": _format_windows_bt_devices(devices)}

        if action in ("connect", "disconnect", "pair"):
            if not clean_dev:
                return {"ok": False, "backend": "windows-bluetooth", "error": f"device_id is required for '{action}'."}
            matches = [
                d for d in devices
                if clean_dev.lower() in str(d.get("FriendlyName") or "").lower()
                or clean_dev.lower() in str(d.get("InstanceId") or "").lower()
            ]
            if not matches:
                # Device not paired on local Windows hardware -> allow caller simulated fallback
                return None
            target_inst = str(matches[0].get("InstanceId") or "")
            target_name = str(matches[0].get("FriendlyName") or clean_dev)
            if action in ("connect", "disconnect") and target_inst and shutil.which("pnputil"):
                sub = "/enable-device" if action == "connect" else "/disable-device"
                p_act = await asyncio.create_subprocess_exec(
                    "pnputil", sub, target_inst,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                out_b, err_b = await asyncio.wait_for(p_act.communicate(), timeout=8)
                msg = (out_b or err_b or b"").decode(errors="replace").strip()
                if p_act.returncode == 0:
                    return {
                        "ok": True,
                        "backend": "windows-bluetooth",
                        "output": f"📡 Bluetooth {action} applied to '{target_name}' ({target_inst}).\n{msg}".strip(),
                    }
                return {
                    "ok": False,
                    "backend": "windows-bluetooth",
                    "error": (
                        f"Windows rejected `{sub}` on '{target_name}' (administrator rights or Settings pairing required): {msg}"
                    ),
                }
            return {
                "ok": True,
                "backend": "windows-bluetooth",
                "output": f"📡 Bluetooth device '{target_name}' status={matches[0].get('Status')} ({target_inst}).",
            }

    if system == "Linux" and shutil.which("bluetoothctl"):
        cmd_map = {
            "scan": ["bluetoothctl", "--timeout", "4", "scan", "on"],
            "list_devices": ["bluetoothctl", "devices"],
            "connect": ["bluetoothctl", "connect", device_id],
            "disconnect": ["bluetoothctl", "disconnect", device_id],
            "pair": ["bluetoothctl", "pair", device_id],
            "device_info": ["bluetoothctl", "info", device_id],
        }
        cmd = cmd_map.get(action)
        if cmd:
            rc, out, err = await _run_bt_subprocess(*cmd, timeout=10.0)
            if rc is None:
                return None
            if rc == 0:
                return {"ok": True, "backend": "bluetoothctl", "output": out or f"bluetoothctl {action} succeeded."}
            combined_low = f"{err}\n{out}".lower()
            if any(hint in combined_low for hint in _NO_BT_HARDWARE_HINTS):
                return None
            return {"ok": False, "backend": "bluetoothctl", "error": err or out or f"bluetoothctl failed ({rc})"}

    if system == "Darwin":
        if shutil.which("blueutil"):
            cmd_map = {
                "scan": ["blueutil", "--inquiry", "4"],
                "list_devices": ["blueutil", "--paired"],
                "connect": ["blueutil", "--connect", device_id],
                "disconnect": ["blueutil", "--disconnect", device_id],
                "pair": ["blueutil", "--pair", device_id],
                "device_info": ["blueutil", "--info", device_id],
            }
            cmd = cmd_map.get(action)
            if cmd:
                rc, out, err = await _run_bt_subprocess(*cmd, timeout=10.0)
                if rc is None:
                    return None
                if rc == 0:
                    return {"ok": True, "backend": "blueutil", "output": out or f"blueutil {action} succeeded."}
                return {"ok": False, "backend": "blueutil", "error": err or out or f"blueutil failed ({rc})"}
        if action in ("scan", "list_devices", "device_info") and shutil.which("system_profiler"):
            rc, out, _ = await _run_bt_subprocess("system_profiler", "SPBluetoothDataType", timeout=10.0)
            if rc == 0 and out:
                return {"ok": True, "backend": "system_profiler", "output": out[:3000]}

    return None
