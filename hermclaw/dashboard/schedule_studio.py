"""Schedule Studio helpers: cron validation, plain-English descriptions, next-run computation, and starter templates."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import re
import time
from typing import Any, Optional

from apscheduler.triggers.cron import CronTrigger

STARTER_AUTOMATIONS: list[dict[str, str]] = [
    {
        "id": "morning-briefing",
        "label": "Morning Daily Briefing",
        "cron": "0 9 * * *",
        "prompt": "Review my open Kanban tasks, active goals, and any high-priority notes. Give me a crisp 5-bullet morning plan.",
    },
    {
        "id": "weekday-eod-wrap",
        "label": "Weekday End-of-Day Summary",
        "cron": "0 18 * * 1-5",
        "prompt": "Summarize today's completed tasks, pending approvals, and anything left open for tomorrow.",
    },
    {
        "id": "every-4h-security-digest",
        "label": "4-Hour Security & Budget Digest",
        "cron": "0 */4 * * *",
        "prompt": "Check SENTINEL status and today's AI spending. Alert me concisely only if anything unusual occurred.",
    },
    {
        "id": "weekly-sunday-review",
        "label": "Weekly Sunday Review",
        "cron": "0 20 * * 0",
        "prompt": "Review progress across all goals this week and propose 3 top priorities for Monday morning.",
    },
]

_KNOWN_CRON_LABELS = {
    "* * * * *": "Every minute",
    "0 * * * *": "Every hour (on the hour)",
    "0 9 * * *": "Every day at 09:00",
    "0 18 * * 1-5": "Every weekday (Mon–Fri) at 18:00",
    "0 */4 * * *": "Every 4 hours",
    "0 20 * * 0": "Every Sunday at 20:00",
}


def validate_and_describe_cron(expr: str, *, next_count: int = 3) -> dict[str, Any]:
    """Validate a standard 5-field crontab string and return human summary + upcoming timestamps."""
    clean = " ".join(str(expr or "").strip().split())
    if not clean:
        raise ValueError("Cron expression cannot be empty.")
    try:
        trigger = CronTrigger.from_crontab(clean)
    except Exception as exc:
        raise ValueError(f"Invalid cron schedule '{clean}': {exc}") from exc

    now = datetime.datetime.now(datetime.timezone.utc).astimezone()
    upcoming: list[str] = []
    upcoming_ts: list[float] = []
    prev_fire: Optional[datetime.datetime] = None
    cur = now
    for _ in range(max(1, min(next_count, 6))):
        nxt = trigger.get_next_fire_time(prev_fire, cur)
        if nxt is None:
            break
        upcoming.append(nxt.strftime("%a %b %d, %H:%M"))
        upcoming_ts.append(nxt.timestamp())
        prev_fire = nxt
        cur = nxt + datetime.timedelta(seconds=1)

    desc = _KNOWN_CRON_LABELS.get(clean)
    if not desc:
        parts = clean.split()
        if len(parts) == 5:
            minute, hour, dom, month, dow = parts
            if minute.isdigit() and hour.isdigit() and dom == "*" and month == "*":
                hhmm = f"{int(hour):02d}:{int(minute):02d}"
                if dow == "*":
                    desc = f"Every day at {hhmm}"
                elif dow == "1-5":
                    desc = f"Weekdays (Mon–Fri) at {hhmm}"
                else:
                    desc = f"Days ({dow}) at {hhmm}"
            elif minute.startswith("*/") and hour == "*":
                desc = f"Every {minute[2:]} minute(s)"
            elif hour.startswith("*/"):
                desc = f"Every {hour[2:]} hour(s)"
            else:
                desc = f"Custom cron ({clean})"
        else:
            desc = f"Cron ({clean})"

    return {
        "valid": True,
        "cron": clean,
        "description": desc,
        "next_runs": upcoming,
        "next_run_ts": upcoming_ts[0] if upcoming_ts else None,
    }


def slugify_job_id(raw_id: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(raw_id or "").strip().lower()).strip("-_")
    return (clean or f"job-{int(time.time())}")[:48]


def record_automation_run(home_dir: Path, entry: dict[str, Any]) -> None:
    """Persist up to 40 recent automation execution records in <home>/automation_history.json."""
    hist_path = Path(home_dir) / "automation_history.json"
    existing: list[dict[str, Any]] = []
    if hist_path.exists():
        try:
            loaded = json.loads(hist_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing = loaded
        except Exception:
            existing = []
    existing.insert(0, entry)
    trimmed = existing[:40]
    hist_path.parent.mkdir(parents=True, exist_ok=True)
    hist_path.write_text(json.dumps(trimmed, indent=2), encoding="utf-8")


def load_automation_history(home_dir: Path, limit: int = 15) -> list[dict[str, Any]]:
    hist_path = Path(home_dir) / "automation_history.json"
    if not hist_path.exists():
        return []
    try:
        loaded = json.loads(hist_path.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            return loaded[:limit]
    except Exception:
        pass
    return []
