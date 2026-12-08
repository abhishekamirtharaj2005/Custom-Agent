"""System information tool.

Gathers system metrics: CPU, RAM, disk, GPU, network, processes,
battery, and OS information. Cross-platform.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from typing import Any, Optional

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec


def _safe_float(val: str) -> Optional[float]:
    cleaned = val.strip()
    if not cleaned or "n/a" in cleaned.lower() or "not supported" in cleaned.lower():
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def query_gpu_metrics() -> dict[str, Any]:
    """Query live GPU utilization, VRAM, and temperature via nvidia-smi (best-effort)."""
    empty: dict[str, Any] = {
        "gpu_available": False,
        "gpu_name": None,
        "gpu_percent": None,
        "gpu_mem_used_mb": None,
        "gpu_mem_total_mb": None,
        "gpu_mem_percent": None,
        "gpu_temp_c": None,
    }
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return empty

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError):
        return empty

    if result.returncode != 0 or not result.stdout.strip():
        return empty

    names: list[str] = []
    utils: list[float] = []
    temps: list[float] = []
    mem_used_sum = 0.0
    mem_total_sum = 0.0
    has_mem = False

    for line in result.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        if parts[0]:
            names.append(parts[0])
        u = _safe_float(parts[1])
        if u is not None:
            utils.append(u)
        used = _safe_float(parts[2])
        total = _safe_float(parts[3])
        if used is not None and total is not None and total > 0:
            mem_used_sum += used
            mem_total_sum += total
            has_mem = True
        if len(parts) >= 5:
            t = _safe_float(parts[4])
            if t is not None:
                temps.append(t)

    if not names and not utils and not has_mem:
        return empty

    gpu_percent = round(sum(utils) / len(utils), 1) if utils else (
        round((mem_used_sum / mem_total_sum) * 100.0, 1) if has_mem else None
    )
    mem_percent = round((mem_used_sum / mem_total_sum) * 100.0, 1) if has_mem else None
    gpu_name = names[0] if len(names) == 1 else (f"{names[0]} (+{len(names) - 1})" if names else "GPU")

    return {
        "gpu_available": True,
        "gpu_name": gpu_name,
        "gpu_percent": gpu_percent,
        "gpu_mem_used_mb": round(mem_used_sum, 1) if has_mem else None,
        "gpu_mem_total_mb": round(mem_total_sum, 1) if has_mem else None,
        "gpu_mem_percent": mem_percent,
        "gpu_temp_c": round(max(temps), 1) if temps else None,
    }


class SystemInfoTool(ToolABC):
    """Gather system information and metrics."""

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="system_info",
            description=(
                "Get system information. Actions: overview (OS, CPU, RAM, disk), "
                "processes (top processes by CPU/memory), network (IP, interfaces), "
                "gpu (GPU info if available), battery (laptop battery status), "
                "env (environment variables)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["overview", "processes", "network", "gpu", "battery", "env"],
                        "description": "What system info to retrieve.",
                    },
                },
                "required": ["action"],
            },
        )

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        action = args.get("action", "overview")
        system = platform.system()

        try:
            if action == "overview":
                return self._overview(system)
            elif action == "processes":
                return self._processes(system)
            elif action == "network":
                return self._network(system)
            elif action == "gpu":
                return self._gpu()
            elif action == "battery":
                return self._battery(system)
            elif action == "env":
                return self._env_vars()
            else:
                return ToolResult(ok=False, output="", error=f"Unknown action: {action}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"System info error: {exc}")

    def _overview(self, system: str) -> ToolResult:
        info = [
            f"OS: {platform.system()} {platform.release()} ({platform.version()})",
            f"Architecture: {platform.machine()}",
            f"Hostname: {platform.node()}",
            f"Python: {platform.python_version()}",
            f"Processor: {platform.processor() or 'N/A'}",
        ]

        if system == "Windows":
            # Get RAM and disk via PowerShell
            try:
                ram = subprocess.run(
                    ["powershell", "-Command",
                     "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB"],
                    capture_output=True, text=True, timeout=5,
                )
                if ram.returncode == 0:
                    info.append(f"Total RAM: {float(ram.stdout.strip()):.1f} GB")
            except Exception:
                pass

            try:
                disk = subprocess.run(
                    ["powershell", "-Command",
                     "Get-PSDrive C | Select-Object @{N='Used';E={[math]::Round($_.Used/1GB,1)}},@{N='Free';E={[math]::Round($_.Free/1GB,1)}} | Format-List"],
                    capture_output=True, text=True, timeout=5,
                )
                if disk.returncode == 0:
                    info.append(f"Disk (C:): {disk.stdout.strip()}")
            except Exception:
                pass
        else:
            try:
                mem = subprocess.run(["free", "-h"], capture_output=True, text=True, timeout=5)
                if mem.returncode == 0:
                    info.append(f"\nMemory:\n{mem.stdout}")
            except Exception:
                pass

            try:
                disk = subprocess.run(["df", "-h", "/"], capture_output=True, text=True, timeout=5)
                if disk.returncode == 0:
                    info.append(f"\nDisk:\n{disk.stdout}")
            except Exception:
                pass

        return ToolResult(ok=True, output="\n".join(info))

    def _processes(self, system: str) -> ToolResult:
        if system == "Windows":
            result = subprocess.run(
                ["powershell", "-Command",
                 "Get-Process | Sort-Object -Property CPU -Descending | Select-Object -First 15 -Property Name, Id, CPU, WorkingSet64 | Format-Table -AutoSize"],
                capture_output=True, text=True, timeout=10,
            )
        else:
            result = subprocess.run(
                ["ps", "aux", "--sort=-pcpu"],
                capture_output=True, text=True, timeout=5,
            )
        output = result.stdout
        if len(output) > 3000:
            output = output[:3000] + "\n... [truncated]"
        return ToolResult(ok=True, output=output)

    def _network(self, system: str) -> ToolResult:
        if system == "Windows":
            result = subprocess.run(
                ["ipconfig", "/all"],
                capture_output=True, text=True, timeout=10,
            )
        else:
            result = subprocess.run(
                ["ip", "addr"],
                capture_output=True, text=True, timeout=5,
            )
        output = result.stdout
        if len(output) > 3000:
            output = output[:3000] + "\n... [truncated]"
        return ToolResult(ok=True, output=output)

    def _gpu(self) -> ToolResult:
        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,temperature.gpu,utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0:
                return ToolResult(ok=True, output=f"GPU Info (NVIDIA):\n{result.stdout}")
        except FileNotFoundError:
            pass

        try:
            result = subprocess.run(
                ["wmic", "path", "win32_VideoController", "get", "name,adapterram,driverversion"],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0:
                return ToolResult(ok=True, output=f"GPU Info:\n{result.stdout}")
        except FileNotFoundError:
            pass

        return ToolResult(ok=True, output="No GPU info available (nvidia-smi not found).")

    def _battery(self, system: str) -> ToolResult:
        if system == "Windows":
            result = subprocess.run(
                ["powershell", "-Command",
                 "(Get-WmiObject win32_battery | Select-Object EstimatedChargeRemaining, BatteryStatus | Format-List)"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                return ToolResult(ok=True, output=f"Battery:\n{result.stdout}")
            return ToolResult(ok=True, output="No battery detected (desktop PC?).")
        else:
            try:
                result = subprocess.run(["upower", "-i", "/org/freedesktop/UPower/devices/battery_BAT0"],
                                       capture_output=True, text=True, timeout=5)
                return ToolResult(ok=True, output=result.stdout)
            except FileNotFoundError:
                return ToolResult(ok=True, output="Battery info not available.")

    def _env_vars(self) -> ToolResult:
        # Show relevant env vars (not all, for security)
        relevant_keys = [
            "PATH", "HOME", "USERPROFILE", "SHELL", "TERM", "LANG",
            "HERMCLAW_HOME", "OLLAMA_HOST", "OPENAI_API_KEY",
            "PYTHONPATH", "VIRTUAL_ENV", "CONDA_DEFAULT_ENV",
        ]
        lines = ["Environment Variables:"]
        for key in relevant_keys:
            val = os.environ.get(key)
            if val:
                # Mask API keys
                if "KEY" in key or "SECRET" in key or "TOKEN" in key:
                    val = val[:4] + "..." + val[-4:] if len(val) > 8 else "***"
                if len(val) > 200:
                    val = val[:200] + "..."
                lines.append(f"  {key}={val}")
        return ToolResult(ok=True, output="\n".join(lines))
