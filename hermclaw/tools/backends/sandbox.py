"""OS-level subprocess tree & memory sandbox guards for local command execution.

- On Windows: binds spawned subprocesses to an anonymous Win32 Job Object with
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (ensuring all spawned child processes
  terminate cleanly on completion or timeout) plus optional job memory ceiling.
- On POSIX: creates a dedicated session/process group so timeouts kill the whole
  descendant tree safely via `os.killpg`.
"""

from __future__ import annotations

import os
import signal
from typing import Any, Optional


class SubprocessTreeSandbox:
    """RAII context/handle attaching OS process-tree & memory guards to a child PID."""

    def __init__(self, pid: Optional[int], *, max_memory_mb: int = 2048) -> None:
        self.pid = pid
        self.max_memory_mb = max(0, int(max_memory_mb))
        self._job_handle: Any = None
        self.active = False

    def attach(self) -> bool:
        if not self.pid or os.name != "nt":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
            JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
            JobObjectExtendedLimitInformation = 9
            PROCESS_SET_QUOTA = 0x0100
            PROCESS_TERMINATE = 0x0001

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _EXTENDED_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            def _create_and_assign(proc_h: wintypes.HANDLE, mem_mb: int) -> Any:
                job = kernel32.CreateJobObjectW(None, None)
                if not job:
                    return None
                info = _EXTENDED_LIMIT()
                flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if mem_mb > 0:
                    flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
                    info.JobMemoryLimit = mem_mb * 1024 * 1024
                info.BasicLimitInformation.LimitFlags = flags
                if not kernel32.SetInformationJobObject(
                    job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
                ):
                    kernel32.CloseHandle(job)
                    return None
                if not kernel32.AssignProcessToJobObject(job, proc_h):
                    kernel32.CloseHandle(job)
                    return None
                return job

            proc_h = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(self.pid))
            if not proc_h:
                return False
            try:
                job = _create_and_assign(proc_h, self.max_memory_mb)
                if job is None and self.max_memory_mb > 0:
                    # Nested CI/container parent jobs may disallow raising a job memory ceiling;
                    # still enforce process-tree cleanup on handle close.
                    job = _create_and_assign(proc_h, 0)
            finally:
                kernel32.CloseHandle(proc_h)

            if not job:
                return False

            self._job_handle = job
            self.active = True
            return True
        except Exception:
            return False

    def kill_tree(self) -> None:
        if os.name == "nt" and self._job_handle:
            try:
                import ctypes

                ctypes.windll.kernel32.TerminateJobObject(self._job_handle, 1)
            except Exception:
                pass
            return
        if os.name != "nt" and self.pid:
            try:
                os.killpg(os.getpgid(int(self.pid)), signal.SIGKILL)
            except Exception:
                pass

    def close(self) -> None:
        if os.name == "nt" and self._job_handle:
            try:
                import ctypes

                ctypes.windll.kernel32.CloseHandle(self._job_handle)
            except Exception:
                pass
            self._job_handle = None
            self.active = False
