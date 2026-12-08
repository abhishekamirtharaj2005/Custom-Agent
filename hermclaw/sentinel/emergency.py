"""Independent Emergency Controller and Manual Kill Switch."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import time
import uuid
import weakref
from typing import Any, Callable, Iterable, Optional

import psutil
import structlog

from hermclaw.sentinel.models import GatewayDecision
from hermclaw.sentinel.store import SentinelStore

logger = structlog.get_logger(__name__)

_PID_LOCK = threading.Lock()
_GLOBAL_ACTIVE_PIDS: dict[int, dict[str, Any]] = {}
_LIVE_CONTROLLERS: "weakref.WeakSet[EmergencyController]" = weakref.WeakSet()


def track_live_pid(pid: Optional[int], label: str = "subprocess", source: str = "tool") -> None:
    """Register an active Hermclaw subprocess PID across live EmergencyControllers."""
    if not pid or pid <= 0 or pid == os.getpid():
        return
    clean_label = str(label or "subprocess")[:140]
    with _PID_LOCK:
        _GLOBAL_ACTIVE_PIDS[int(pid)] = {
            "pid": int(pid),
            "label": clean_label,
            "source": str(source or "tool")[:32],
            "started_at": time.time(),
        }
        ctrls = list(_LIVE_CONTROLLERS)
    for ctrl in ctrls:
        ctrl.register_pid(int(pid), clean_label)


def untrack_live_pid(pid: Optional[int]) -> None:
    """Unregister a finished Hermclaw subprocess PID."""
    if not pid or pid <= 0:
        return
    with _PID_LOCK:
        _GLOBAL_ACTIVE_PIDS.pop(int(pid), None)
        ctrls = list(_LIVE_CONTROLLERS)
    for ctrl in ctrls:
        ctrl.unregister_pid(int(pid))


def _kill_pid_tree(pid: int) -> bool:
    """Terminate a subprocess and its children cleanly on Windows or POSIX."""
    if not pid or pid <= 0 or pid == os.getpid():
        return False
    killed = False
    try:
        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=0.5)
        except psutil.TimeoutExpired:
            proc.kill()
        killed = True
    except psutil.NoSuchProcess:
        return False
    except Exception:
        pass

    if os.name == "nt":
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=5,
            )
            killed = killed or (res.returncode == 0)
        except Exception:
            pass
    elif not killed:
        try:
            import signal

            os.kill(pid, signal.SIGTERM)
            killed = True
        except Exception:
            pass
    return killed


class EmergencyController:
    """Enforces containment and kill-switch halts completely outside the LLM."""

    def __init__(
        self,
        store: SentinelStore,
        *,
        web_policy: Optional[Any] = None,
        agent_isolation: Optional[Any] = None,
        notify_callback: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> None:
        self._store = store
        self._web_policy = web_policy
        self.agent_isolation = agent_isolation
        self._notify = notify_callback
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._active_pids: dict[int, str] = {}
        with _PID_LOCK:
            _LIVE_CONTROLLERS.add(self)

    def register_task(self, task: asyncio.Task[Any]) -> None:
        self._active_tasks.add(task)
        task.add_done_callback(lambda t: self._active_tasks.discard(t))

    def register_pid(self, pid: int, label: str = "subprocess") -> None:
        if pid and pid > 0 and pid != os.getpid():
            self._active_pids[int(pid)] = str(label or "subprocess")[:140]

    def unregister_pid(self, pid: int) -> None:
        self._active_pids.pop(int(pid), None)

    def list_live_processes(self) -> dict[str, Any]:
        """Return currently running Hermclaw-tracked child processes and async tasks."""
        merged: dict[int, dict[str, Any]] = {}
        with _PID_LOCK:
            for pid, meta in _GLOBAL_ACTIVE_PIDS.items():
                merged[pid] = dict(meta)
        for pid, label in list(self._active_pids.items()):
            merged.setdefault(pid, {"pid": pid, "label": label, "source": "tracked", "started_at": None})

        live_procs: list[dict[str, Any]] = []
        stale_pids: list[int] = []
        for pid in sorted(merged.keys()):
            meta = merged[pid]
            if pid <= 0 or pid == os.getpid() or not psutil.pid_exists(pid):
                stale_pids.append(pid)
                continue
            try:
                proc = psutil.Process(pid)
                status = proc.status()
                if status == psutil.STATUS_ZOMBIE:
                    stale_pids.append(pid)
                    continue
                mem_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
                proc_name = proc.name()
                started = meta.get("started_at") or proc.create_time()
            except psutil.NoSuchProcess:
                stale_pids.append(pid)
                continue
            except psutil.AccessDenied:
                status = "running"
                mem_mb = None
                proc_name = "restricted"
                started = meta.get("started_at")
            live_procs.append({
                "pid": pid,
                "label": meta.get("label", "subprocess"),
                "source": meta.get("source", "tool"),
                "name": proc_name,
                "status": status,
                "memory_mb": mem_mb,
                "started_at": started,
            })

        for dead_pid in stale_pids:
            self.unregister_pid(dead_pid)
            with _PID_LOCK:
                _GLOBAL_ACTIVE_PIDS.pop(dead_pid, None)

        active_tasks: list[dict[str, Any]] = []
        for t in list(self._active_tasks):
            if t.done():
                self._active_tasks.discard(t)
                continue
            active_tasks.append({
                "name": t.get_name() if hasattr(t, "get_name") else "background_task",
                "cancelling": bool(getattr(t, "cancelling", lambda: 0)()),
            })
        return {
            "processes": live_procs,
            "process_count": len(live_procs),
            "active_tasks": active_tasks,
            "task_count": len(active_tasks),
        }

    def stop_process(self, pid: int, *, authorized_by: str = "operator") -> dict[str, Any]:
        """Stop an active Hermclaw-tracked child process by PID."""
        if not authorized_by or authorized_by.startswith(("agent:", "llm:", "sub_", "tool:")):
            raise PermissionError("Agents cannot invoke EmergencyController.stop_process.")
        target_pid = int(pid)
        if target_pid <= 0 or target_pid == os.getpid():
            return {"ok": False, "error": f"Refused to stop invalid or host PID {target_pid}."}

        with _PID_LOCK:
            tracked = (target_pid in self._active_pids) or (target_pid in _GLOBAL_ACTIVE_PIDS)
            meta = dict(_GLOBAL_ACTIVE_PIDS.get(target_pid) or {})
        label = meta.get("label") or self._active_pids.get(target_pid) or "subprocess"
        if not tracked:
            return {"ok": False, "error": f"PID {target_pid} is not an active Hermclaw-tracked process."}

        killed = _kill_pid_tree(target_pid)
        untrack_live_pid(target_pid)
        self.unregister_pid(target_pid)
        self._store.append_audit_event(
            profile="default",
            agent_id="system",
            principal_id=authorized_by,
            requested_action="stop_process",
            target_resource=f"pid:{target_pid}",
            authorization_result="allow",
            risk_score=25,
            risk_level="low",
            policy_applied="operator_process_stop",
            execution_outcome="stopped" if killed else "already_exited",
            details={"pid": target_pid, "label": label, "killed": killed},
        )
        return {"ok": True, "pid": target_pid, "label": label, "killed": killed}

    def get_state(self) -> dict[str, Any]:
        with self._store._lock:
            row = self._store._db.execute("SELECT * FROM emergency_state WHERE id = 1").fetchone()
        if row is None:
            return {
                "mode": "normal",
                "reason": "",
                "triggered_by": "",
                "network_locked": False,
                "memory_frozen": False,
                "suspended_tools": [],
                "updated_at": time.time(),
            }
        d = dict(row)
        return {
            "mode": d["mode"],
            "reason": d["reason"] or "",
            "triggered_by": d["triggered_by"] or "",
            "network_locked": bool(d["network_locked"]),
            "memory_frozen": bool(d["memory_frozen"]),
            "suspended_tools": json.loads(d.get("suspended_tools_json") or "[]"),
            "updated_at": d["updated_at"],
        }

    @property
    def is_kill_switch_active(self) -> bool:
        return self.get_state()["mode"] == "kill_switch"

    @property
    def is_memory_frozen(self) -> bool:
        st = self.get_state()
        return st["mode"] == "kill_switch" or bool(st["memory_frozen"])

    @property
    def is_network_locked(self) -> bool:
        st = self.get_state()
        return st["mode"] == "kill_switch" or bool(st["network_locked"])

    def check_tool_allowed(self, tool_name: str) -> Optional[GatewayDecision]:
        """Fast gate returning a GatewayDecision block if tool is halted by emergency mode."""
        st = self.get_state()
        mode = st["mode"]
        if mode == "kill_switch":
            return GatewayDecision(
                allowed=False,
                decision="contained",
                reason=f"EMERGENCY KILL SWITCH ACTIVE ({st['reason']}). Operator unlock required before resuming.",
                policy_applied="emergency_kill_switch",
                risk_score=100,
                risk_level="critical",
                target_resource=tool_name,
            )
        if mode == "contained":
            suspended = set(st["suspended_tools"])
            if "*" in suspended or tool_name in suspended:
                return GatewayDecision(
                    allowed=False,
                    decision="contained",
                    reason=f"Tool '{tool_name}' suspended under Emergency Containment ({st['reason']}).",
                    policy_applied="emergency_containment",
                    risk_score=95,
                    risk_level="critical",
                    target_resource=tool_name,
                )
        return None

    def _terminate_tracked_processes_and_tasks(self) -> list[str]:
        actions: list[str] = []
        # 1. Cancel tracked asyncio tasks (subagents / workers)
        cancelled = 0
        for task in list(self._active_tasks):
            if not task.done():
                task.cancel()
                cancelled += 1
        if cancelled:
            actions.append(f"cancelled_{cancelled}_tasks")

        # 2. Terminate tracked subprocess PIDs (including process tree on Windows)
        with _PID_LOCK:
            all_pids = set(self._active_pids.keys()) | set(_GLOBAL_ACTIVE_PIDS.keys())
        killed_pids = 0
        for pid in list(all_pids):
            try:
                if _kill_pid_tree(pid):
                    killed_pids += 1
            finally:
                untrack_live_pid(pid)
                self._active_pids.pop(pid, None)
        if killed_pids:
            actions.append(f"killed_{killed_pids}_subprocesses")
        return actions

    def _revoke_locks_and_agents(self, reason: str) -> list[str]:
        actions: list[str] = []
        with self._store._lock:
            cur_locks = self._store._db.execute(
                "UPDATE intent_locks SET status = 'suspended', revoked_reason = ? WHERE status = 'active'",
                (reason,),
            )
            cur_agents = self._store._db.execute(
                "UPDATE agent_identities SET status = 'terminated' WHERE status = 'active'"
            )
            self._store._db.commit()
        if cur_locks.rowcount:
            actions.append(f"suspended_{cur_locks.rowcount}_intent_locks")
        if cur_agents.rowcount:
            actions.append(f"terminated_{cur_agents.rowcount}_agent_identities")
        return actions

    def activate_kill_switch(self, *, reason: str, triggered_by: str = "operator") -> dict[str, Any]:
        """Trigger hard global Emergency Kill Switch across tools, subagents, network, and memory."""
        actions = ["suspended_all_tools", "locked_network", "froze_memory"]
        actions.extend(self._terminate_tracked_processes_and_tasks())
        actions.extend(self._revoke_locks_and_agents(f"Kill switch: {reason}"))

        if self.agent_isolation is not None:
            actions.extend(self.agent_isolation.terminate_all(reason=reason))
        if self._web_policy is not None:
            self._web_policy.update(network_enabled=False)

        with self._store._lock:
            self._store._db.execute(
                "UPDATE emergency_state SET mode='kill_switch', reason=?, triggered_by=?, "
                "network_locked=1, memory_frozen=1, suspended_tools_json='[\"*\"]', updated_at=? WHERE id=1",
                (reason, triggered_by, time.time()),
            )
            inc_id = f"inc_{uuid.uuid4().hex[:12]}"
            self._store._db.execute(
                "INSERT INTO security_incidents ("
                "incident_id, timestamp, severity, category, agent_id, risk_score, "
                "description, evidence_json, containment_action, resolved"
                ") VALUES (?, ?, 'critical', 'kill_switch', 'system', 100, ?, ?, 'kill_switch', 0)",
                (inc_id, time.time(), reason, json.dumps({"triggered_by": triggered_by, "actions": actions})),
            )
            self._store._db.commit()

        self._store.append_audit_event(
            profile="default",
            agent_id="system",
            principal_id=triggered_by,
            requested_action="emergency",
            target_resource="kill_switch",
            authorization_result="contained",
            risk_score=100,
            risk_level="critical",
            policy_applied="emergency_kill_switch",
            execution_outcome="success",
            details={"reason": reason, "actions": actions, "incident_id": inc_id},
        )
        logger.critical("sentinel.kill_switch_activated", triggered_by=triggered_by, reason=reason, actions=actions)
        if self._notify is not None:
            try:
                self._notify({"type": "emergency_state", "mode": "kill_switch", "reason": reason, "actions": actions})
            except Exception:
                pass
        return {"mode": "kill_switch", "actions_taken": actions, "incident_id": inc_id}

    def contain(
        self,
        *,
        reason: str,
        suspended_tools: Iterable[str] = ("shell", "code_exec", "process", "computer", "app_launcher", "delegate"),
        freeze_memory: bool = True,
        lock_network: bool = False,
        triggered_by: str = "sentinel",
    ) -> dict[str, Any]:
        """Enter selective Emergency Containment, preserving forensic audit logs."""
        tools_list = sorted(set(suspended_tools))
        actions = [f"suspended_tools:{len(tools_list)}"]
        actions.extend(self._terminate_tracked_processes_and_tasks())
        if freeze_memory:
            actions.append("froze_memory")
        if lock_network:
            actions.append("locked_network")
            if self._web_policy is not None:
                self._web_policy.update(network_enabled=False)

        with self._store._lock:
            cur = self.get_state()
            merged_tools = sorted(set(cur["suspended_tools"]) | set(tools_list))
            new_mode = "kill_switch" if cur["mode"] == "kill_switch" else "contained"
            self._store._db.execute(
                "UPDATE emergency_state SET mode=?, reason=?, triggered_by=?, "
                "network_locked=?, memory_frozen=?, suspended_tools_json=?, updated_at=? WHERE id=1",
                (
                    new_mode,
                    reason,
                    triggered_by,
                    1 if (lock_network or cur["network_locked"]) else 0,
                    1 if (freeze_memory or cur["memory_frozen"]) else 0,
                    json.dumps(merged_tools),
                    time.time(),
                ),
            )
            self._store._db.commit()

        self._store.append_audit_event(
            profile="default",
            agent_id="system",
            principal_id=triggered_by,
            requested_action="emergency",
            target_resource="containment",
            authorization_result="contained",
            risk_score=85,
            risk_level="critical",
            policy_applied="emergency_containment",
            execution_outcome="success",
            details={"reason": reason, "suspended_tools": tools_list, "actions": actions},
        )
        logger.warning("sentinel.emergency_containment", reason=reason, actions=actions)
        if self._notify is not None:
            try:
                self._notify({"type": "emergency_state", "mode": new_mode, "reason": reason, "actions": actions})
            except Exception:
                pass
        return {"mode": new_mode, "actions_taken": actions, "suspended_tools": merged_tools}

    def resume(
        self,
        *,
        authorized_by: str,
        reason: str = "Resumed by authorized operator",
        restore_network: bool = True,
    ) -> dict[str, Any]:
        """Explicit human-authorized resume from kill_switch or containment."""
        if not authorized_by or authorized_by.startswith(("agent:", "llm:", "sub_", "tool:")):
            raise PermissionError("Agent/LLM cannot deactivate SENTINEL emergency controls.")
        with self._store._lock:
            self._store._db.execute(
                "UPDATE emergency_state SET mode='normal', reason=?, triggered_by=?, "
                "network_locked=0, memory_frozen=0, suspended_tools_json='[]', updated_at=? WHERE id=1",
                (reason, authorized_by, time.time()),
            )
            self._store._db.commit()
        if restore_network and self._web_policy is not None:
            self._web_policy.update(network_enabled=True)

        self._store.append_audit_event(
            profile="default",
            agent_id="system",
            principal_id=authorized_by,
            requested_action="emergency_resume",
            target_resource="emergency_state",
            authorization_result="allow",
            risk_score=15,
            risk_level="low",
            policy_applied="operator_resume",
            execution_outcome="success",
            details={"reason": reason},
        )
        if self._notify is not None:
            try:
                self._notify({"type": "emergency_state", "mode": "normal", "reason": reason})
            except Exception:
                pass
        return {"mode": "normal", "reason": reason}
