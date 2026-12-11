"""Scheduler tool: let the agent schedule recurring and one-shot tasks.

Builds on background threads to provide:
- One-shot timers ("remind me in 30 minutes")
- Recurring interval tasks ("check email every hour")
- Named schedules that persist across sessions via SQLite

When a timer fires, it sends a desktop notification using ctypes MessageBox.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

logger = structlog.get_logger(__name__)

_SCHEDULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    task_type TEXT NOT NULL,
    schedule TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    last_run REAL,
    next_run REAL,
    run_count INTEGER DEFAULT 0,
    max_runs INTEGER,
    created_at REAL NOT NULL
);
"""

# ---- Duration parsing ----

_DUR_RE = re.compile(r"(\d+)\s*(s|sec|second|seconds|m|min|minute|minutes|h|hr|hour|hours|d|day|days)$", re.I)
_UNITS = {"s": 1, "sec": 1, "second": 1, "seconds": 1,
          "m": 60, "min": 60, "minute": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hour": 3600, "hours": 3600,
          "d": 86400, "day": 86400, "days": 86400}


def _parse_duration(s: str) -> Optional[float]:
    """Parse a duration string like '30m', '2h', '1 minute', 'every 1 min', or 'in 15m' into seconds."""
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    # Try direct number (assume seconds)
    try:
        return float(s)
    except ValueError:
        pass

    # Strip conversational prefixes: e.g. "every 1 min", "in 5 minutes", "each 30s"
    s_cleaned = re.sub(r"^(?:every|in|each|after|for)\s+", "", s, flags=re.I).strip()
    m = _DUR_RE.match(s_cleaned)
    if m:
        return int(m.group(1)) * _UNITS[m.group(2).lower()]

    # Fallback: scan for embedded duration token e.g. "remind me in 10 minutes"
    m_search = re.search(
        r"\b(\d+)\s*(s|sec|second|seconds|m|min|minute|minutes|h|hr|hour|hours|d|day|days)\b",
        s,
        re.I,
    )
    if m_search:
        return int(m_search.group(1)) * _UNITS[m_search.group(2).lower()]

    return None


# ---- Active timers (in-process) ----

_active_timers: dict[str, threading.Timer] = {}


def _fire_notification(
    task_id: str,
    name: str,
    prompt: str,
    db: ScheduleDB,
    interval_secs: Optional[float] = None,
    max_runs: Optional[int] = None,
    *,
    mode: str = "reminder",
    task_executor: Optional[Any] = None,
    event_loop: Optional[asyncio.AbstractEventLoop] = None,
) -> None:
    """Called when a timer fires. Runs agent task (if mode='task') or shows reminder notification."""
    logger.info("scheduler.fired", task_id=task_id, name=name, mode=mode)
    db.mark_run(task_id)

    ran_agent = False
    if mode == "task" and task_executor is not None and event_loop is not None and not event_loop.is_closed():
        try:
            fut = asyncio.run_coroutine_threadsafe(task_executor(task_id, prompt), event_loop)
            fut.result(timeout=180.0)
            ran_agent = True
        except Exception as exc:
            logger.warning("scheduler.task_execution_failed", task_id=task_id, error=str(exc))

    if not ran_agent:
        # Show Windows notification for reminders (or fallback if loop unavailable)
        try:
            FLAGS = 0x40 | 0x1000  # MB_ICONINFORMATION | MB_SYSTEMMODAL
            title = "Hermclaw Reminder"
            ctypes.windll.user32.MessageBoxW(0, prompt, title, FLAGS)
        except Exception:
            logger.debug("scheduler.notify_failed", task_id=task_id)

    # If interval, reschedule (check max_runs)
    if interval_secs and interval_secs > 0:
        task = db.get(task_id)
        if task and task["status"] == "active":
            if max_runs and task["run_count"] >= max_runs:
                logger.info("scheduler.max_runs_reached", task_id=task_id)
                return
            _start_timer(
                task_id,
                name,
                prompt,
                interval_secs,
                db,
                interval_secs,
                max_runs,
                mode=mode,
                task_executor=task_executor,
                event_loop=event_loop,
            )


def _start_timer(
    task_id: str,
    name: str,
    prompt: str,
    delay_secs: float,
    db: "ScheduleDB",
    interval_secs: Optional[float] = None,
    max_runs: Optional[int] = None,
    *,
    mode: str = "reminder",
    task_executor: Optional[Any] = None,
    event_loop: Optional[asyncio.AbstractEventLoop] = None,
) -> None:
    """Start a background timer that fires after delay_secs."""
    # Cancel existing timer for this task if any
    if task_id in _active_timers:
        _active_timers[task_id].cancel()

    timer = threading.Timer(
        delay_secs,
        _fire_notification,
        args=(task_id, name, prompt, db, interval_secs, max_runs),
        kwargs={"mode": mode, "task_executor": task_executor, "event_loop": event_loop},
    )
    timer.daemon = True
    timer.name = f"hermclaw-scheduler-{task_id}"
    timer.start()
    _active_timers[task_id] = timer

    # Update next_run in DB
    db.set_next_run(task_id, time.time() + delay_secs)
    logger.info("scheduler.timer_started", task_id=task_id, delay_secs=delay_secs, mode=mode)


class ScheduleDB:
    """SQLite-backed schedule persistence."""

    def __init__(self, db_path: Path) -> None:
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEDULE_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def create(self, name: str, task_type: str, schedule: str, prompt: str,
               max_runs: Optional[int] = None) -> str:
        tid = uuid.uuid4().hex[:8]
        now = time.time()
        self._db.execute(
            "INSERT INTO scheduled_tasks (id, name, task_type, schedule, prompt, max_runs, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (tid, name, task_type, schedule, prompt, max_runs, now),
        )
        self._db.commit()
        return tid

    def get(self, task_id: str) -> Optional[dict]:
        row = self._db.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_active(self) -> list[dict]:
        rows = self._db.execute(
            "SELECT * FROM scheduled_tasks WHERE status = 'active' ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_all(self) -> list[dict]:
        rows = self._db.execute("SELECT * FROM scheduled_tasks ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def set_next_run(self, task_id: str, next_run: float) -> None:
        self._db.execute(
            "UPDATE scheduled_tasks SET next_run = ? WHERE id = ?",
            (next_run, task_id),
        )
        self._db.commit()

    def mark_run(self, task_id: str) -> None:
        now = time.time()
        task = self._db.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            return
        run_count = (task["run_count"] or 0) + 1
        max_runs = task["max_runs"]

        if max_runs and run_count >= max_runs:
            self._db.execute(
                "UPDATE scheduled_tasks SET run_count = ?, last_run = ?, status = 'completed' WHERE id = ?",
                (run_count, now, task_id),
            )
        else:
            self._db.execute(
                "UPDATE scheduled_tasks SET run_count = ?, last_run = ? WHERE id = ?",
                (run_count, now, task_id),
            )
        self._db.commit()

    def cancel(self, task_id: str) -> bool:
        cur = self._db.execute(
            "UPDATE scheduled_tasks SET status = 'cancelled' WHERE id = ? AND status = 'active'",
            (task_id,),
        )
        self._db.commit()
        # Also cancel the in-process timer
        if task_id in _active_timers:
            _active_timers[task_id].cancel()
            del _active_timers[task_id]
        return cur.rowcount > 0

    def pause(self, task_id: str) -> bool:
        cur = self._db.execute(
            "UPDATE scheduled_tasks SET status = 'paused' WHERE id = ? AND status = 'active'",
            (task_id,),
        )
        self._db.commit()
        if task_id in _active_timers:
            _active_timers[task_id].cancel()
            del _active_timers[task_id]
        return cur.rowcount > 0

    def resume(self, task_id: str) -> bool:
        cur = self._db.execute(
            "UPDATE scheduled_tasks SET status = 'active' WHERE id = ? AND status = 'paused'",
            (task_id,),
        )
        self._db.commit()
        return cur.rowcount > 0


# Global instance
_db: Optional[ScheduleDB] = None


def _get_db() -> ScheduleDB:
    global _db
    if _db is None:
        db_path = Path.home() / ".hermclaw" / "schedules.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _db = ScheduleDB(db_path)
    return _db


class SchedulerTool(ToolABC):
    """Schedule recurring and one-shot tasks with actual timers."""

    def __init__(self, db: Optional[ScheduleDB] = None, task_executor: Optional[Any] = None) -> None:
        self._db = db
        self._task_executor = task_executor
        self._task_modes: dict[str, str] = {}

    def _get_active_db(self) -> ScheduleDB:
        if self._db is not None:
            return self._db
        return _get_db()

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="scheduler",
            description=(
                "Schedule tasks and reminders to run at specific times or recurring intervals. "
                "Actions:\n"
                "- 'create': create a new scheduled reminder (requires 'schedule' and 'prompt')\n"
                "- 'list': list all active and paused schedules\n"
                "- 'cancel': cancel a scheduled task by 'task_id'\n"
                "- 'pause': pause a task by 'task_id'\n"
                "- 'resume': resume a paused task by 'task_id'\n"
                "Examples:\n"
                "- One-time reminder: {\"action\": \"create\", \"task_type\": \"once\", \"schedule\": \"10m\", \"prompt\": \"Submit report\"}\n"
                "- Recurring interval: {\"action\": \"create\", \"task_type\": \"interval\", \"schedule\": \"1m\", \"prompt\": \"Drink water\"}\n"
                "When the timer fires, a desktop notification is displayed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "list", "cancel", "pause", "resume"],
                        "description": "Action to perform. For 'create', you MUST ALSO provide 'schedule' and 'prompt'.",
                    },
                    "schedule": {
                        "type": "string",
                        "description": "Timing required for 'create': duration or interval string like '30s', '1m', '15m', '2h', '1d'.",
                    },
                    "prompt": {
                        "type": "string",
                        "description": "Reminder text or message required for 'create': shown when timer fires.",
                    },
                    "task_type": {
                        "type": "string",
                        "enum": ["once", "interval"],
                        "description": "Schedule type: 'once' for a one-time timer or 'interval' for recurring repeats.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["reminder", "task"],
                        "description": "Use 'reminder' (default) for a popup reminder, or 'task' to execute 'prompt' autonomously as an agent task when it fires.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional human-readable title for the task (e.g. 'Water reminder').",
                    },
                    "task_id": {
                        "type": "string",
                        "description": "Task ID required for 'cancel', 'pause', and 'resume'.",
                    },
                    "max_runs": {
                        "type": "integer",
                        "description": "Optional maximum number of times to run for interval tasks.",
                    },
                },
                "required": ["action"],
            },
        )

    def _extract_create_args(self, args: dict[str, Any]) -> tuple[str, str, str, str, Optional[int]]:
        """Extract and normalize arguments for 'create' action with generous aliasing and fallback inference.

        Returns: (name, task_type, schedule, prompt, max_runs)
        """
        raw_name = str(args.get("name") or args.get("title") or args.get("summary") or "").strip()
        raw_task_type = str(args.get("task_type") or args.get("type") or "").strip().lower()
        raw_schedule = str(
            args.get("schedule")
            or args.get("interval")
            or args.get("delay")
            or args.get("time")
            or args.get("duration")
            or args.get("frequency")
            or args.get("every")
            or args.get("when")
            or ""
        ).strip()
        raw_prompt = str(
            args.get("prompt")
            or args.get("message")
            or args.get("reminder")
            or args.get("text")
            or args.get("task")
            or args.get("content")
            or args.get("instruction")
            or args.get("description")
            or ""
        ).strip()
        max_runs = args.get("max_runs")

        # 1. Fallback duration extraction from name, prompt, or other arguments if schedule is missing
        schedule = raw_schedule
        if not schedule:
            candidates = [raw_name, raw_prompt] + [
                str(v) for k, v in args.items()
                if k not in ("action", "max_runs") and isinstance(v, (str, int))
            ]
            for cand in candidates:
                if cand:
                    m = re.search(
                        r"\b(?:every|in|each|after)?\s*(\d+)\s*(s|sec|second|seconds|m|min|minute|minutes|h|hr|hour|hours|d|day|days)\b",
                        cand,
                        re.I,
                    )
                    if m:
                        schedule = m.group(0).strip()
                        break

        # 2. Infer task_type if not explicitly 'once' or 'interval'
        task_type = raw_task_type
        if task_type not in ("once", "interval"):
            combined_text = f"{raw_task_type} {raw_schedule} {raw_name} {raw_prompt} {schedule}".lower()
            if any(w in combined_text for w in ["every", "interval", "repeat", "recurring", "each"]):
                task_type = "interval"
            else:
                task_type = "once"

        # 3. Fallback prompt from name if prompt is missing
        prompt = raw_prompt
        if not prompt and raw_name and raw_name.lower() not in ("unnamed task", "task", "reminder"):
            prompt = raw_name

        # 4. Fallback name from prompt
        name = raw_name
        if not name:
            if prompt:
                name = prompt[:30] + ("..." if len(prompt) > 30 else "")
            else:
                name = "Hermclaw Reminder"

        return name, task_type, schedule, prompt, max_runs

    async def execute(self, args: dict[str, Any]) -> ToolResult:
        raw_action = str(args.get("action", "")).strip().lower()
        # Aliases for create
        if raw_action in ("add", "new", "schedule", "remind", "set"):
            action = "create"
        else:
            action = raw_action

        db = self._get_active_db()

        try:
            if action == "create":
                name, task_type, schedule, prompt, max_runs = self._extract_create_args(args)

                # Validate required fields with explicit guidance
                missing = []
                if not schedule:
                    missing.append("'schedule' (e.g. '1m', '30s', '2h')")
                if not prompt:
                    missing.append("'prompt' (e.g. 'Drink water', 'Check inbox')")

                if missing:
                    return ToolResult(
                        ok=False,
                        output="",
                        error=(
                            f"Missing required parameter(s) for action='create': {', '.join(missing)}.\n"
                            "To schedule a reminder or task, you MUST supply both 'schedule' and 'prompt'.\n"
                            "Example call:\n"
                            '{"action": "create", "task_type": "interval", "schedule": "1m", "prompt": "Drink water", "name": "Water reminder"}'
                        ),
                    )

                delay_secs = _parse_duration(schedule)
                if delay_secs is None or delay_secs <= 0:
                    return ToolResult(
                        ok=False,
                        output="",
                        error=(
                            f"Cannot parse duration: '{schedule}'. Use formats like '30s', '1m', '5m', '2h', '1d'.\n"
                            "Example: '1m' for 1 minute, '30s' for 30 seconds."
                        ),
                    )

                if task_type == "once":
                    max_runs = 1

                tid = db.create(name, task_type, schedule, prompt, max_runs)
                req_mode = str(args.get("mode") or "").strip().lower()
                if args.get("execute") is True or req_mode == "task":
                    exec_mode = "task"
                else:
                    exec_mode = "reminder"
                self._task_modes[tid] = exec_mode
                try:
                    loop: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None

                # Start the actual timer!
                interval_secs = delay_secs if task_type == "interval" else None
                _start_timer(
                    tid,
                    name,
                    prompt,
                    delay_secs,
                    db,
                    interval_secs,
                    max_runs,
                    mode=exec_mode,
                    task_executor=self._task_executor,
                    event_loop=loop,
                )

                action_note = (
                    "The task will execute automatically when the timer fires (no PIN asked at execution)."
                    if exec_mode == "task"
                    else "A desktop notification will pop up when it fires."
                )
                return ToolResult(
                    ok=True,
                    output=(
                        f"Timer [{tid}] '{name}' set for {schedule} ({delay_secs:.0f}s)\n"
                        f"Type: {task_type} ({exec_mode})\n"
                        f"{'Instruction' if exec_mode == 'task' else 'Reminder'}: {prompt}\n"
                        f"{action_note}"
                    ),
                )

            elif action == "list":
                tasks = db.list_active()
                if not tasks:
                    return ToolResult(ok=True, output="No active schedules.")
                lines = ["Active Schedules:"]
                for t in tasks:
                    runs = f"({t['run_count']}/{t['max_runs']})" if t.get("max_runs") else f"({t['run_count']} runs)"
                    remaining = ""
                    if t.get("next_run"):
                        secs_left = t["next_run"] - time.time()
                        if secs_left > 0:
                            remaining = f" | fires in {secs_left:.0f}s"
                        else:
                            remaining = " | overdue"
                    active = "[ON]" if t["id"] in _active_timers else "[PAUSED]"
                    lines.append(
                        f"  {active} [{t['id']}] {t['task_type']} @ {t['schedule']} "
                        f"{runs}{remaining} | {t['name']}"
                    )
                return ToolResult(ok=True, output="\n".join(lines))

            elif action == "cancel":
                tid = str(args.get("task_id") or args.get("id") or args.get("tid") or "").strip()
                if not tid:
                    return ToolResult(ok=False, output="", error="'task_id' required for cancel. Run action='list' to see active task IDs.")
                ok = db.cancel(tid)
                return ToolResult(ok=ok, output=f"Cancelled: {tid}" if ok else "", error="Task not found or not active." if not ok else None)

            elif action == "pause":
                tid = str(args.get("task_id") or args.get("id") or args.get("tid") or "").strip()
                if not tid:
                    return ToolResult(ok=False, output="", error="'task_id' required for pause. Run action='list' to see active task IDs.")
                ok = db.pause(tid)
                return ToolResult(ok=ok, output=f"Paused: {tid}" if ok else "", error="Task not found or not active." if not ok else None)

            elif action == "resume":
                tid = str(args.get("task_id") or args.get("id") or args.get("tid") or "").strip()
                if not tid:
                    return ToolResult(ok=False, output="", error="'task_id' required for resume. Run action='list' to see active task IDs.")
                ok = db.resume(tid)
                if ok:
                    task = db.get(tid)
                    if task:
                        delay = _parse_duration(task["schedule"])
                        if delay:
                            interval = delay if task["task_type"] == "interval" else None
                            _start_timer(tid, task["name"], task["prompt"], delay, db, interval, task.get("max_runs"))
                return ToolResult(ok=ok, output=f"Resumed: {tid}" if ok else "", error="Task not found or not paused." if not ok else None)

            else:
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"Unknown action: '{action}'. Supported actions: 'create', 'list', 'cancel', 'pause', 'resume'.",
                )

        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"Scheduler error: {exc}")
