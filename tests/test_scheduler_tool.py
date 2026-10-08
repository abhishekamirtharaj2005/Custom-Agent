from __future__ import annotations

import asyncio
from pathlib import Path
import pytest

from hermclaw.brain.self_healing import SelfHealingEngine
from hermclaw.tools.base import ToolResult
from hermclaw.tools.scheduler_tool import ScheduleDB, SchedulerTool, _parse_duration


def test_parse_duration_variants():
    assert _parse_duration("30s") == 30.0
    assert _parse_duration("1m") == 60.0
    assert _parse_duration("2h") == 7200.0
    assert _parse_duration("1d") == 86400.0

    # Conversational prefixes
    assert _parse_duration("every 1 min") == 60.0
    assert _parse_duration("every 10 minutes") == 600.0
    assert _parse_duration("in 15m") == 900.0
    assert _parse_duration("each 30 seconds") == 30.0

    # Embedded in conversational sentence
    assert _parse_duration("remind me in 5 minutes to stretch") == 300.0

    # Invalid / empty
    assert _parse_duration("") is None
    assert _parse_duration("sometime tomorrow") is None


@pytest.mark.asyncio
async def test_scheduler_tool_create_standard(tmp_path: Path):
    db = ScheduleDB(tmp_path / "test_schedules.db")
    tool = SchedulerTool(db=db)

    res = await tool.execute({
        "action": "create",
        "task_type": "interval",
        "schedule": "1m",
        "prompt": "Drink water",
        "name": "Water Reminder",
    })

    assert res.ok
    assert "Water Reminder" in res.output
    assert "Drink water" in res.output

    # Verify task exists in DB
    tasks = db.list_active()
    assert len(tasks) == 1
    assert tasks[0]["schedule"] == "1m"
    assert tasks[0]["prompt"] == "Drink water"


@pytest.mark.asyncio
async def test_scheduler_tool_create_aliased(tmp_path: Path):
    db = ScheduleDB(tmp_path / "test_schedules.db")
    tool = SchedulerTool(db=db)

    # Uses 'interval', 'message', 'title' instead of standard keys
    res = await tool.execute({
        "action": "create",
        "interval": "5m",
        "message": "Check the oven",
        "title": "Oven timer",
    })

    assert res.ok
    assert "Oven timer" in res.output
    tasks = db.list_active()
    assert len(tasks) == 1
    assert tasks[0]["schedule"] == "5m"
    assert tasks[0]["prompt"] == "Check the oven"


@pytest.mark.asyncio
async def test_scheduler_tool_create_inferred_from_name(tmp_path: Path):
    db = ScheduleDB(tmp_path / "test_schedules.db")
    tool = SchedulerTool(db=db)

    # When openrouter/auto or weak models pass only name="remind me to drink water every 1 min"
    res = await tool.execute({
        "action": "create",
        "name": "remind me to drink water every 1 min",
    })

    assert res.ok
    assert "every 1 min" in res.output or "60s" in res.output
    tasks = db.list_active()
    assert len(tasks) == 1
    assert tasks[0]["task_type"] == "interval"
    assert "drink water" in tasks[0]["prompt"].lower()


@pytest.mark.asyncio
async def test_scheduler_tool_missing_parameters_actionable_error(tmp_path: Path):
    db = ScheduleDB(tmp_path / "test_schedules.db")
    tool = SchedulerTool(db=db)

    # Call with action create only and no other arguments
    res = await tool.execute({"action": "create"})

    assert not res.ok
    assert "Missing required parameter" in res.error
    assert "Example call:" in res.error
    assert '{"action": "create"' in res.error


@pytest.mark.asyncio
async def test_scheduler_tool_crud_lifecycle(tmp_path: Path):
    db = ScheduleDB(tmp_path / "test_schedules.db")
    tool = SchedulerTool(db=db)

    # 1. Create
    res_create = await tool.execute({
        "action": "create",
        "schedule": "30s",
        "prompt": "Stand up",
        "name": "Standup reminder",
    })
    assert res_create.ok
    tasks = db.list_active()
    assert len(tasks) == 1
    tid = tasks[0]["id"]

    # 2. List
    res_list = await tool.execute({"action": "list"})
    assert res_list.ok
    assert tid in res_list.output
    assert "Standup reminder" in res_list.output

    # 3. Pause
    res_pause = await tool.execute({"action": "pause", "task_id": tid})
    assert res_pause.ok
    assert f"Paused: {tid}" in res_pause.output

    # 4. Resume
    res_resume = await tool.execute({"action": "resume", "task_id": tid})
    assert res_resume.ok
    assert f"Resumed: {tid}" in res_resume.output

    # 5. Cancel
    res_cancel = await tool.execute({"action": "cancel", "task_id": tid})
    assert res_cancel.ok
    assert f"Cancelled: {tid}" in res_cancel.output
    assert len(db.list_active()) == 0


@pytest.mark.asyncio
async def test_self_healing_scheduler_diagnosis():
    engine = SelfHealingEngine()
    failed_res = ToolResult(
        ok=False,
        output="",
        error="Missing required parameter(s) for action='create': 'schedule' (e.g. '1m', '30s', '2h') and 'prompt'.",
    )

    diagnosed = await engine.heal_or_diagnose("scheduler", {"action": "create"}, failed_res)
    assert not diagnosed.ok
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in diagnosed.error
    assert "Root Cause: The scheduler tool was invoked with missing timing" in diagnosed.error
    assert '"schedule": "1m"' in diagnosed.error
