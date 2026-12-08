"""Docker ephemeral-container execution backend.

Runs each command in a fresh, disposable container. Network is disabled
by default (tools.docker_network: none) to close the SSRF path that
Hermes Agent's own docs flag against unrestricted sandboxed execution.
"""

from __future__ import annotations

import asyncio
import shlex
from typing import Optional

from hermclaw.sentinel.emergency import track_live_pid, untrack_live_pid
from hermclaw.tools.base import ToolResult

DEFAULT_IMAGE = "python:3.11-slim"
DEFAULT_TIMEOUT_S = 60


async def run_docker_command(
    command: str,
    image: str = DEFAULT_IMAGE,
    network: Optional[str] = "none",
    timeout_s: int = DEFAULT_TIMEOUT_S,
    workspace_host_path: Optional[str] = None,
    workspace_container_path: str = "/workspace",
) -> ToolResult:
    """Runs `command` inside a fresh hardened container via `docker run --rm`."""
    import uuid

    container_name = f"hermclaw_sbx_{uuid.uuid4().hex[:12]}"
    docker_args = [
        "docker", "run", "--rm",
        "--name", container_name,
        "--network", network or "none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--memory=512m",
        "--cpus=1",
    ]
    if workspace_host_path:
        docker_args += ["-v", f"{workspace_host_path}:{workspace_container_path}", "-w", workspace_container_path]
    docker_args += [image, "/bin/sh", "-c", command]
    try:
        proc = await asyncio.create_subprocess_exec(
            *docker_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        track_live_pid(proc.pid, f"docker: {command}", source="docker")
        try:
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                try:
                    kill_p = await asyncio.create_subprocess_exec(
                        "docker", "rm", "-f", container_name,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(kill_p.wait(), timeout=5)
                except Exception:
                    pass
                return ToolResult(ok=False, output="", error=f"Docker command timed out after {timeout_s}s")
        finally:
            untrack_live_pid(proc.pid)

        ok = proc.returncode == 0
        return ToolResult(
            ok=ok,
            output=stdout.decode(errors="replace"),
            error=stderr.decode(errors="replace") if not ok else None,
            metadata={"returncode": proc.returncode, "image": image},
        )
    except FileNotFoundError:
        return ToolResult(ok=False, output="", error="docker executable not found on PATH")
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, output="", error=str(exc))
