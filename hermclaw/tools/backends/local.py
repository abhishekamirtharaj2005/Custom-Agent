"""Local subprocess execution backend.

This is the ONLY place in Hermclaw (besides its sibling backends in this
package) that is permitted to call asyncio.create_subprocess_exec /
subprocess.Popen. It is never reached implicitly -- the shell tool is not
even registered unless tools.shell_enabled is true AND tools.backend is
"local".
"""

from __future__ import annotations

import asyncio
import os
from typing import Optional

from hermclaw.sentinel.emergency import track_live_pid, untrack_live_pid
from hermclaw.tools.backends.sandbox import SubprocessTreeSandbox
from hermclaw.tools.base import ToolResult

DEFAULT_TIMEOUT_S = 30


async def run_local_command(
    command: str,
    cwd: Optional[str] = None,
    env: Optional[dict[str, str]] = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> ToolResult:
    """Execute `command` via PowerShell/sh in a subprocess with an explicitly
    scoped environment and OS process-tree/memory sandbox."""
    effective_env = env if env is not None else scoped_env()
    try:
        if os.name == "nt":
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=effective_env,
            )
        else:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=effective_env,
                start_new_session=True,
            )
        sandbox = SubprocessTreeSandbox(proc.pid, max_memory_mb=2048)
        sandboxed = sandbox.attach()
        track_live_pid(proc.pid, f"shell: {command}", source="local")
        try:
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except asyncio.TimeoutError:
                sandbox.kill_tree()
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
                return ToolResult(ok=False, output="", error=f"Command timed out after {timeout_s}s")
        finally:
            untrack_live_pid(proc.pid)
            sandbox.close()

        output = stdout.decode(errors="replace")
        err = stderr.decode(errors="replace")
        ok = proc.returncode == 0
        if not ok:
            err_msg = err.strip()
            if not err_msg:
                err_msg = output.strip() or f"Command exited with code {proc.returncode}"
        else:
            err_msg = None
        return ToolResult(
            ok=ok,
            output=output,
            error=err_msg,
            metadata={"returncode": proc.returncode, "job_sandboxed": sandboxed},
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(ok=False, output="", error=str(exc))


def scoped_env(extra_allowed: Optional[list[str]] = None) -> dict[str, str]:
    """Build a minimal environment for subprocess execution: PATH/HOME/LANG
    only by default, plus any explicitly allow-listed variables for this
    specific tool call. Never forwards the full parent environment."""
    base_keys = [
        "PATH", "HOME", "LANG", "LC_ALL",
        # Essential Windows system environment variables (non-secret OS runtime keys;
        # COMPUTERNAME is required by Windows shutdown.exe to avoid error 203).
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
        "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "PATHEXT", "OS",
        "PROCESSOR_ARCHITECTURE", "PUBLIC", "COMPUTERNAME", "USERNAME", "USERDOMAIN", "PROGRAMDATA",
    ]
    env = {k: os.environ[k] for k in base_keys if k in os.environ}
    if extra_allowed:
        for k in extra_allowed:
            if k in os.environ:
                env[k] = os.environ[k]
    return env
