"""Tests for Read-Parallel / Write-Serial wave scheduler, read-only ToolResultCache, and live SSE tool streaming."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hermclaw.brain.agent_loop import HermclawAgent, ToolCallRecord
from hermclaw.brain.memory.store import MemoryStore
from hermclaw.brain.parallel_exec import (
    ToolResultCache,
    execute_tool_batch,
    is_call_read_only,
    partition_tool_waves,
)
from hermclaw.brain.profiles import IdentityFiles, ProfileManager
from hermclaw.brain.transports.base import AgentResponse, ToolCallRequest, Usage
from hermclaw.brain.transports.fake import FakeTransport
from hermclaw.config import ModelConfig
from hermclaw.dashboard.service import DashboardService
from hermclaw.skills.registry import SkillRegistry
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolABC, ToolDispatcher, ToolResult, ToolSpec


def test_read_only_classification_and_custom_spec():
    assert is_call_read_only("file_read", {"path": "a.py"}) is True
    assert is_call_read_only("grep_search", {"pattern": "foo"}) is True
    assert is_call_read_only("git", {"action": "status"}) is True
    assert is_call_read_only("git", {"action": "diff"}) is True
    assert is_call_read_only("git", {"action": "stash", "stash_action": "list"}) is True
    assert is_call_read_only("git", {"action": "checkpoint"}) is False
    assert is_call_read_only("lsp", {"action": "diagnostics"}) is True
    assert is_call_read_only("lsp", {"action": "install_server"}) is False
    assert is_call_read_only("kanban", {"action": "list_boards"}) is True
    assert is_call_read_only("kanban", {"action": "add_task"}) is False
    assert is_call_read_only("todo", {"action": "list"}) is True
    assert is_call_read_only("todo", {"action": "add"}) is False
    assert is_call_read_only("goals", {"action": "show"}) is True
    assert is_call_read_only("goals", {"action": "create"}) is False
    assert is_call_read_only("memory", {"action": "search"}) is True
    assert is_call_read_only("memory", {"action": "store"}) is False

    # Mutating / stateful / UI / unknown default to write-serial
    assert is_call_read_only("file_write", {"path": "a.py", "content": "x"}) is False
    assert is_call_read_only("shell", {"command": "ls"}) is False
    assert is_call_read_only("computer", {"action": "screenshot"}) is False
    assert is_call_read_only("unknown_mcp_tool", {}) is False

    # Explicit ToolSpec.read_only override works cleanly for custom tools
    custom_spec = ToolSpec(name="custom_ro", description="", parameters={}, read_only=True)
    assert is_call_read_only("custom_ro", {}, spec=custom_spec) is True


@pytest.mark.asyncio
async def test_wave_scheduler_runs_reads_parallel_and_writes_serial():
    events_log: list[str] = []
    active_reads = 0
    max_concurrent_reads = 0
    saw_active_read_during_write = False

    class _MockDispatcher:
        async def dispatch(self, name: str, args: dict[str, Any]) -> ToolResult:
            nonlocal active_reads, max_concurrent_reads, saw_active_read_during_write
            if name in ("file_read", "list_dir"):
                active_reads += 1
                max_concurrent_reads = max(max_concurrent_reads, active_reads)
                events_log.append(f"start:{name}:{args.get('id')}")
                await asyncio.sleep(0.03)
                events_log.append(f"end:{name}:{args.get('id')}")
                active_reads -= 1
                return ToolResult(ok=True, output=f"read:{args.get('id')}")
            else:
                if active_reads > 0:
                    saw_active_read_during_write = True
                events_log.append(f"write:{name}:{args.get('id')}")
                await asyncio.sleep(0.02)
                events_log.append(f"write_done:{name}:{args.get('id')}")
                return ToolResult(ok=True, output=f"wrote:{args.get('id')}")

    batch = [
        {"id": "0", "name": "file_read", "arguments": {"path": "a.py", "id": 0}},
        {"id": "1", "name": "list_dir", "arguments": {"path": ".", "id": 1}},
        {"id": "2", "name": "file_write", "arguments": {"path": "a.py", "content": "new", "id": 2}},
        {"id": "3", "name": "shell", "arguments": {"command": "pytest", "id": 3}},
        {"id": "4", "name": "file_read", "arguments": {"path": "a.py", "id": 4}},
    ]
    disp = _MockDispatcher()
    waves = partition_tool_waves(disp, batch)
    assert [(is_ro, len(items)) for is_ro, items in waves] == [
        (True, 2),
        (False, 1),
        (False, 1),
        (True, 1),
    ]

    par = await execute_tool_batch(disp, batch, max_concurrent=5)
    assert len(par.results) == 5
    assert par.waves == 4
    assert par.write_barriers == 2
    assert max_concurrent_reads == 2
    assert saw_active_read_during_write is False

    # Write 2 finished before Write 3 started, and Read 4 started after Write 3 finished
    assert events_log.index("write_done:file_write:2") < events_log.index("write:shell:3")
    assert events_log.index("write_done:shell:3") < events_log.index("start:file_read:4")


@pytest.mark.asyncio
async def test_tool_result_cache_hits_dedup_and_invalidation(tmp_path: Path):
    f1 = tmp_path / "one.txt"
    f2 = tmp_path / "two.txt"
    f1.write_text("v1", encoding="utf-8")
    f2.write_text("stay", encoding="utf-8")

    cache = ToolResultCache(ttl_seconds=60.0)
    calls: list[tuple[str, dict[str, Any]]] = []

    class _CountingDispatcher:
        async def dispatch(self, name: str, args: dict[str, Any]) -> ToolResult:
            calls.append((name, dict(args)))
            if name == "file_read":
                p = Path(args["path"])
                return ToolResult(ok=True, output=p.read_text(encoding="utf-8"))
            if name == "file_write":
                p = Path(args["path"])
                p.write_text(args["content"], encoding="utf-8")
                return ToolResult(ok=True, output="written")
            if name == "web_search":
                return ToolResult(ok=True, output=f"results for {args['query']}")
            if name == "list_dir":
                return ToolResult(ok=True, output="one.txt\ntwo.txt")
            if name == "kanban":
                return ToolResult(ok=True, output="boards" if args["action"] == "list_boards" else "added")
            if name == "shell":
                return ToolResult(ok=True, output="ok")
            return ToolResult(ok=True, output="ok")

    disp = _CountingDispatcher()

    # 1. Duplicate read inside same wave executes only once + sets cache
    res1 = await execute_tool_batch(
        disp,
        [
            {"id": "c1", "name": "file_read", "arguments": {"path": str(f1)}},
            {"id": "c2", "name": "file_read", "arguments": {"path": str(f1)}},
            {"id": "c3", "name": "file_read", "arguments": {"path": str(f2)}},
            {"id": "c4", "name": "list_dir", "arguments": {"path": str(tmp_path)}},
            {"id": "c5", "name": "web_search", "arguments": {"query": "hermclaw"}},
            {"id": "c6", "name": "kanban", "arguments": {"action": "list_boards"}},
        ],
        cache=cache,
    )
    assert len(calls) == 5  # 6 calls, 1 intra-wave duplicate deduped!
    assert res1.cache_hits == 1
    assert res1.results[1]["result"].metadata.get("cache_hit") is True

    # 2. Mutating f1 invalidates f1 + list_dir, keeps f2 + web_search + kanban cached
    calls.clear()
    res2 = await execute_tool_batch(
        disp,
        [
            {"id": "w1", "name": "file_write", "arguments": {"path": str(f1), "content": "v2"}},
            {"id": "r1", "name": "file_read", "arguments": {"path": str(f1)}},
            {"id": "r2", "name": "file_read", "arguments": {"path": str(f2)}},
            {"id": "r3", "name": "list_dir", "arguments": {"path": str(tmp_path)}},
            {"id": "r4", "name": "web_search", "arguments": {"query": "hermclaw"}},
        ],
        cache=cache,
    )
    called_names = [c[0] for c in calls]
    assert called_names == ["file_write", "file_read", "list_dir"]
    assert res2.results[1]["result"].output == "v2"
    assert res2.results[2]["result"].output == "stay"
    assert res2.results[2]["cached"] is True
    assert res2.results[4]["cached"] is True

    # 3. External disk modification detected cleanly via mtime_ns check
    f2.write_text("modified_externally", encoding="utf-8")
    now = time.time() + 2.0
    os.utime(f2, (now, now))
    calls.clear()
    res3 = await execute_tool_batch(
        disp,
        [{"id": "r5", "name": "file_read", "arguments": {"path": str(f2)}}],
        cache=cache,
    )
    assert len(calls) == 1
    assert res3.results[0]["result"].output == "modified_externally"

    # 4. no_cache bypass forces fresh call
    calls.clear()
    res4 = await execute_tool_batch(
        disp,
        [{"id": "r6", "name": "web_search", "arguments": {"query": "hermclaw", "no_cache": True}}],
        cache=cache,
    )
    assert len(calls) == 1
    assert res4.results[0]["cached"] is False


@pytest.mark.asyncio
async def test_agent_loop_cache_waves_and_tool_events(tmp_path: Path):
    paths = ProfileManager(tmp_path).ensure_profile("default")
    target = paths.workspace_dir / "data.txt"
    target.write_text("initial", encoding="utf-8")
    store = MemoryStore(paths.state_db)
    session_id = await store.a_create_session(channel="test", model="fake")
    identity = IdentityFiles(paths)
    skills = SkillRegistry(paths.skills_dir)

    dispatcher = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    dispatch_log: list[str] = []

    class _RoRead(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="file_read",
                description="read",
                parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
                read_only=True,
            )

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            dispatch_log.append("read")
            return ToolResult(ok=True, output=Path(args["path"]).read_text(encoding="utf-8"))

    class _WriteTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="file_write",
                description="write",
                parameters={"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}},
            )

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            dispatch_log.append("write")
            Path(args["path"]).write_text(args["content"], encoding="utf-8")
            return ToolResult(ok=True, output="ok")

    dispatcher.register(_RoRead())
    dispatcher.register(_WriteTool())

    transport = FakeTransport([
        AgentResponse(
            text="",
            tool_calls=[
                ToolCallRequest(id="1", name="file_read", arguments={"path": str(target)}),
                ToolCallRequest(id="2", name="file_read", arguments={"path": str(target)}),
                ToolCallRequest(id="3", name="file_write", arguments={"path": str(target), "content": "updated"}),
                ToolCallRequest(id="4", name="file_read", arguments={"path": str(target)}),
            ],
            stop_reason="tool_use",
            usage=Usage(),
        ),
        AgentResponse(text="Done updating.", tool_calls=[], stop_reason="end_turn", usage=Usage()),
    ])

    agent = HermclawAgent(
        profile="default",
        memory_store=store,
        identity_files=identity,
        skill_registry=skills,
        tool_dispatcher=dispatcher,
        transport=transport,
        model_config=ModelConfig(provider="anthropic", model_name="fake"),
    )

    emitted: list[dict[str, Any]] = []
    agent.on_tool_event = emitted.append

    turn = await agent.run_turn(session_id, "Update file")
    assert turn.text == "Done updating."
    # First read ran once (second was deduped), then write, then fresh read after invalidation
    assert dispatch_log == ["read", "write", "read"]
    assert turn.tool_calls_made[0].result.output == "initial"
    assert turn.tool_calls_made[1].result.output == "initial"
    assert turn.tool_calls_made[1].result.metadata.get("cache_hit") is True
    assert turn.tool_calls_made[3].result.output == "updated"

    starts = [e for e in emitted if e["type"] == "tool_start"]
    ends = [e for e in emitted if e["type"] == "tool_end"]
    assert len(starts) == 4
    assert len(ends) == 4
    assert any(e["mode"] == "write_serial" for e in starts)
    assert any(e["cached"] is True for e in ends)


@pytest.mark.asyncio
async def test_dashboard_stream_message_emits_live_tool_events(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    svc = DashboardService()

    class _FakeTransport:
        on_stream_chunk = None

    class _FakeAgent:
        def __init__(self) -> None:
            self.transport = _FakeTransport()
            self.on_tool_event = None

        async def run_turn(self, session_id: str, message: str, stream: bool = False):
            assert self.on_tool_event is not None
            self.on_tool_event({
                "type": "tool_start",
                "tool": "file_read",
                "tool_call_id": "t1",
                "mode": "read_parallel",
                "arguments": {"path": "README.md"},
            })
            self.on_tool_event({
                "type": "tool_end",
                "tool": "file_read",
                "tool_call_id": "t1",
                "mode": "read_parallel",
                "ok": True,
                "cached": True,
                "elapsed_ms": 0.4,
                "preview": "# HermClaw",
            })
            if callable(self.transport.on_stream_chunk):
                self.transport.on_stream_chunk("Hello stream")
            return SimpleNamespace(
                text="Hello stream",
                tool_calls_made=[
                    ToolCallRecord(
                        name="file_read",
                        arguments={"path": "README.md"},
                        result=ToolResult(ok=True, output="# HermClaw", metadata={"cache_hit": True}),
                    )
                ],
                usage=SimpleNamespace(input_tokens=10, output_tokens=4),
            )

    fake_runtime = SimpleNamespace(agent=_FakeAgent(), memory_store=SimpleNamespace())

    async def _fake_get_runtime():
        return fake_runtime

    monkeypatch.setattr(svc, "get_runtime", _fake_get_runtime)

    frames: list[dict[str, Any]] = []
    async for raw_sse in svc.stream_message("s_live_1", "Read README"):
        assert raw_sse.startswith("data: ")
        frames.append(json.loads(raw_sse[6:].strip()))

    types = [f["type"] for f in frames]
    assert types == ["tool_start", "tool_end", "chunk", "done"]
    assert frames[1]["cached"] is True
    assert frames[3]["data"]["tools_executed"][0]["cached"] is True
    assert fake_runtime.agent.on_tool_event is None  # Restored cleanly in finally
