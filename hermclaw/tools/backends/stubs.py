"""Container & Cloud Sandbox adapters for Singularity/Apptainer, Modal, and Daytona.

Activates live execution when the corresponding CLI/SDK and credentials are
configured, or returns actionable configuration guidance otherwise.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
from typing import Any, Optional

import httpx

from hermclaw.tools.base import ToolResult


async def run_singularity_command(
    command: str,
    *,
    image: str = "docker://python:3.11-slim",
    timeout_s: int = 90,
    workspace_host_path: Optional[str] = None,
    **kwargs: Any,
) -> ToolResult:
    """Execute inside an Apptainer/Singularity container if installed on PATH."""
    exe = shutil.which("apptainer") or shutil.which("singularity")
    if not exe:
        return ToolResult(
            ok=False,
            output="",
            error=(
                "Singularity/Apptainer CLI not found on PATH. Install Apptainer/Singularity, "
                "or switch `tools.backend` to `local` or `docker`."
            ),
        )
    cmd_args = [exe, "exec", "--containall", "--no-home"]
    if workspace_host_path:
        cmd_args.extend(["--bind", f"{workspace_host_path}:/workspace", "--pwd", "/workspace"])
    cmd_args.extend([image, "/bin/sh", "-c", command])
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        ok = proc.returncode == 0
        return ToolResult(
            ok=ok,
            output=(stdout or b"").decode(errors="replace"),
            error=(stderr or b"").decode(errors="replace") if not ok else None,
            metadata={"returncode": proc.returncode, "backend": "singularity", "image": image},
        )
    except asyncio.TimeoutError:
        return ToolResult(ok=False, output="", error=f"Singularity command timed out after {timeout_s}s")
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"Singularity execution failed: {exc}")


async def run_modal_command(
    command: str,
    *,
    timeout_s: int = 90,
    **kwargs: Any,
) -> ToolResult:
    """Execute inside an isolated ephemeral Modal Sandbox when SDK + credentials are ready."""
    if not (os.environ.get("MODAL_TOKEN_ID") and os.environ.get("MODAL_TOKEN_SECRET")):
        return ToolResult(
            ok=False,
            output="",
            error="Modal sandbox requires MODAL_TOKEN_ID and MODAL_TOKEN_SECRET environment variables.",
        )
    if importlib.util.find_spec("modal") is None:
        return ToolResult(
            ok=False,
            output="",
            error="Modal Python package not installed (`pip install modal`).",
        )

    def _run_modal_sync() -> tuple[int, str, str]:
        import modal  # type: ignore[import-not-found]

        app = modal.App.lookup("hermclaw-sandbox", create_if_missing=True)
        sb = modal.Sandbox.create(app=app, timeout=timeout_s, block_network=True)
        try:
            proc = sb.exec("/bin/sh", "-c", command)
            out = proc.stdout.read()
            err = proc.stderr.read()
            proc.wait()
            return int(proc.returncode or 0), str(out or ""), str(err or "")
        finally:
            sb.terminate()

    try:
        rc, out, err = await asyncio.wait_for(asyncio.to_thread(_run_modal_sync), timeout=timeout_s + 15)
        ok = rc == 0
        return ToolResult(
            ok=ok,
            output=out,
            error=(err or f"Modal command exited with code {rc}") if not ok else None,
            metadata={"returncode": rc, "backend": "modal"},
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"Modal sandbox failed: {exc}")


async def run_daytona_command(
    command: str,
    *,
    timeout_s: int = 90,
    workspace_id: Optional[str] = None,
    **kwargs: Any,
) -> ToolResult:
    """Execute inside a Daytona cloud workspace toolbox when API credentials exist."""
    api_key = os.environ.get("DAYTONA_API_KEY", "").strip()
    if not api_key:
        return ToolResult(
            ok=False,
            output="",
            error="Daytona sandbox requires DAYTONA_API_KEY (and optional DAYTONA_API_URL / DAYTONA_WORKSPACE_ID).",
        )
    base_url = (os.environ.get("DAYTONA_API_URL") or "https://app.daytona.io/api").rstrip("/")
    ws_id = (workspace_id or os.environ.get("DAYTONA_WORKSPACE_ID") or "").strip()
    if not ws_id:
        return ToolResult(
            ok=False,
            output="",
            error="Set DAYTONA_WORKSPACE_ID to target an active Daytona cloud sandbox workspace.",
        )
    try:
        async with httpx.AsyncClient(timeout=float(timeout_s)) as client:
            resp = await client.post(
                f"{base_url}/toolbox/{ws_id}/toolbox/process/execute",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"command": command},
            )
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
        rc = int(data.get("exitCode", data.get("returncode", 0)) or 0)
        out = str(data.get("result", data.get("stdout", "")) or "")
        err = str(data.get("stderr", "") or "")
        ok = rc == 0
        return ToolResult(
            ok=ok,
            output=out,
            error=(err or out or f"Daytona command exited with code {rc}") if not ok else None,
            metadata={"returncode": rc, "backend": "daytona", "workspace_id": ws_id},
        )
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"Daytona sandbox failed: {exc}")

