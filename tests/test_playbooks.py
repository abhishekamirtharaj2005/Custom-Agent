"""Tests for Persistent Multi-Step Workflow Playbooks (engine, tool, CLI, and Dashboard API)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hermclaw.brain.parallel_exec import is_call_read_only
from hermclaw.brain.playbooks import (
    BUILTIN_TEMPLATES,
    PlaybookDefinition,
    PlaybookRunner,
    PlaybookStore,
    render_templates,
    validate_playbook,
    validate_playbook_name,
)
from hermclaw.cli import app as cli_app
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolABC, ToolDispatcher, ToolResult, ToolSpec
from hermclaw.tools.playbook_tool import PlaybookTool


def test_template_rendering_and_validation():
    assert validate_playbook_name("repo-health-check") == "repo-health-check"
    with pytest.raises(ValueError):
        validate_playbook_name("../escape")
    with pytest.raises(ValueError):
        validate_playbook_name("bad/name")

    rendered = render_templates(
        {
            "cmd": "echo {{vars.msg}}",
            "summary": "Prev={{prev}}; S1={{steps.s1.output}}; Ok={{steps.s1.ok}}",
            "count": 3,
        },
        variables={"msg": "hi"},
        step_outputs={"s1": {"output": "green", "ok": True}},
        prev_output="green",
    )
    assert rendered == {
        "cmd": "echo hi",
        "summary": "Prev=green; S1=green; Ok=True",
        "count": 3,
    }

    bad_pb = PlaybookDefinition.from_dict({
        "name": "bad_flow",
        "steps": [
            {"id": "a", "kind": "tool", "tool": "missing_tool"},
            {"id": "a", "kind": "agent", "prompt": "", "when": "bad_expr"},
        ],
    })
    errs = validate_playbook(bad_pb, available_tools={"file_read", "shell"})
    assert any("Duplicate step id" in e for e in errs)
    assert any("unknown tool" in e for e in errs)
    assert any("non-empty 'prompt'" in e for e in errs)
    assert any("Unsupported condition" in e for e in errs)


@pytest.mark.asyncio
async def test_playbook_parallel_conditions_and_hybrid_agent(tmp_path: Path):
    active = 0
    max_active = 0

    class _MockTool(ToolABC):
        def __init__(self, name: str) -> None:
            self._name = name

        def spec(self) -> ToolSpec:
            return ToolSpec(name=self._name, description=self._name, parameters={"type": "object", "properties": {}})

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.03)
            active -= 1
            return ToolResult(ok=True, output=f"{self._name}:{args.get('tag', '')}")

    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    disp.register(_MockTool("t_one"))
    disp.register(_MockTool("t_two"))
    disp.register(_MockTool("t_skip"))

    agent_prompts: list[str] = []

    async def _fake_agent(prompt: str, preferred_tools=None) -> str:
        agent_prompts.append(prompt)
        return f"SUMMARY({len(prompt)})"

    pb = PlaybookDefinition.from_dict({
        "name": "hybrid_test",
        "variables": {"tag": "alpha"},
        "steps": [
            {
                "id": "fanout",
                "kind": "parallel",
                "steps": [
                    {"id": "b1", "kind": "tool", "tool": "t_one", "args": {"tag": "{{vars.tag}}"}},
                    {"id": "b2", "kind": "tool", "tool": "t_two", "args": {"tag": "{{vars.tag}}"}},
                ],
            },
            {"id": "skipped_step", "kind": "tool", "tool": "t_skip", "when": "contains:NEVER_PRESENT"},
            {"id": "agent_step", "kind": "agent", "prompt": "Summarize:\n{{prev}}", "when": "step:fanout.ok"},
        ],
    })

    store = PlaybookStore(tmp_path / "playbooks")
    events: list[dict[str, Any]] = []
    runner = PlaybookRunner(disp, agent_executor=_fake_agent, store=store, on_step_event=events.append)
    rec = await runner.run(pb)

    assert rec["status"] == "completed"
    assert max_active == 2
    assert [s["status"] for s in rec["steps"]] == ["completed", "skipped", "completed"]
    assert "t_one:alpha" in agent_prompts[0]
    assert "t_two:alpha" in agent_prompts[0]
    assert rec["final_output"].startswith("SUMMARY(")
    assert any(e["type"] == "playbook_step_end" and e["step_id"] == "fanout" for e in events)


@pytest.mark.asyncio
async def test_playbook_retries_timeout_and_crash_resume(tmp_path: Path):
    counts = {"step1": 0, "flaky": 0, "step3": 0}
    state = {"fail_step3": True}

    class _StepTool(ToolABC):
        def __init__(self, key: str) -> None:
            self._key = key

        def spec(self) -> ToolSpec:
            return ToolSpec(name=self._key, description=self._key, parameters={"type": "object", "properties": {}})

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            counts[self._key] += 1
            if self._key == "flaky" and counts["flaky"] == 1:
                return ToolResult(ok=False, output="", error="transient flake")
            if self._key == "step3" and state["fail_step3"]:
                return ToolResult(ok=False, output="", error="step3 failed on pass 1")
            return ToolResult(ok=True, output=f"{self._key}_ok:{args.get('input', '')}")

    class _SlowTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(name="slow", description="slow", parameters={"type": "object", "properties": {}})

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            await asyncio.sleep(0.3)
            return ToolResult(ok=True, output="late")

    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    for name in ("step1", "flaky", "step3"):
        disp.register(_StepTool(name))
    disp.register(_SlowTool())

    store = PlaybookStore(tmp_path / "playbooks")
    pb = PlaybookDefinition.from_dict({
        "name": "resume_flow",
        "steps": [
            {"id": "s1", "kind": "tool", "tool": "step1", "args": {"input": "seed"}},
            {"id": "s2", "kind": "tool", "tool": "flaky", "args": {"input": "{{prev}}"}, "retries": 1},
            {"id": "s3", "kind": "tool", "tool": "step3", "args": {"input": "{{steps.s1.output}}"}},
        ],
    })
    store.save(pb)

    runner = PlaybookRunner(disp, store=store)
    run1 = await runner.run(pb)
    assert run1["status"] == "failed"
    assert run1["failed_step_id"] == "s3"
    assert counts == {"step1": 1, "flaky": 2, "step3": 1}

    # Resume after fixing step3 -> s1 and s2 must be skipped cleanly without re-executing!
    state["fail_step3"] = False
    run2 = await runner.run(pb, resume_run_id=run1["run_id"])
    assert run2["status"] == "completed"
    assert run2["resumed_from"] == run1["run_id"]
    assert counts == {"step1": 1, "flaky": 2, "step3": 2}
    assert run2["steps"][0]["resumed_skip"] is True
    assert run2["steps"][1]["resumed_skip"] is True
    assert run2["final_output"] == "step3_ok:step1_ok:seed"

    # Timeout check
    slow_pb = PlaybookDefinition.from_dict({
        "name": "timeout_flow",
        "steps": [{"id": "slow_step", "kind": "tool", "tool": "slow", "timeout_s": 0.05}],
    })
    t_run = await runner.run(slow_pb)
    assert t_run["status"] == "failed"
    assert "timed out" in (t_run["steps"][0]["error"] or "")


@pytest.mark.asyncio
async def test_playbook_tool_crud_validate_run_and_read_only(tmp_path: Path):
    class _EchoTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(name="echo_tool", description="echo", parameters={"type": "object", "properties": {"msg": {"type": "string"}}})

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            return ToolResult(ok=True, output=f"ECHO:{args.get('msg', '')}")

    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    disp.register(_EchoTool())
    tool = PlaybookTool(playbooks_dir=tmp_path / "playbooks", dispatcher=disp)
    disp.register(tool)

    assert is_call_read_only("playbook", {"action": "list"}) is True
    assert is_call_read_only("playbook", {"action": "history"}) is True
    assert is_call_read_only("playbook", {"action": "run"}) is False
    assert is_call_read_only("playbook", {"action": "create"}) is False

    res_create = await tool.execute({
        "action": "create",
        "name": "demo-echo",
        "description": "Echo demo",
        "variables": {"msg": "world"},
        "steps": [{"id": "s1", "kind": "tool", "tool": "echo_tool", "args": {"msg": "{{vars.msg}}"}}],
    })
    assert res_create.ok is True

    res_list = await tool.execute({"action": "list"})
    assert res_list.ok is True
    assert "demo-echo" in res_list.output
    assert "repo-health-check" in res_list.output

    res_val = await tool.execute({"action": "validate", "name": "demo-echo"})
    assert res_val.ok is True
    assert res_val.metadata["valid"] is True

    res_run = await tool.execute({"action": "run", "name": "demo-echo", "variables": {"msg": "hermclaw"}})
    assert res_run.ok is True
    assert "ECHO:hermclaw" in res_run.output

    res_hist = await tool.execute({"action": "history", "name": "demo-echo"})
    assert res_hist.ok is True
    assert "demo-echo" in res_hist.output

    res_del = await tool.execute({"action": "delete", "name": "demo-echo"})
    assert res_del.ok is True


def test_playbook_cli_and_dashboard_endpoints(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path))
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)

    # 1. CLI offline commands (list, create-template, show, history, delete)
    runner = CliRunner()
    r1 = runner.invoke(cli_app, ["--profile", "default", "playbook", "create-template", "repo-health-check", "--name", "my-health"])
    assert r1.exit_code == 0, r1.output
    assert "my-health" in r1.output

    r2 = runner.invoke(cli_app, ["--profile", "default", "playbook", "list"])
    assert r2.exit_code == 0, r2.output
    assert "my-health" in r2.output

    r3 = runner.invoke(cli_app, ["--profile", "default", "playbook", "show", "my-health"])
    assert r3.exit_code == 0, r3.output
    assert "git_inspect" in r3.output

    r4 = runner.invoke(cli_app, ["--profile", "default", "playbook", "delete", "my-health"])
    assert r4.exit_code == 0, r4.output

    # 2. Dashboard REST endpoints
    class _PingTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(name="ping_tool", description="ping", parameters={"type": "object", "properties": {"v": {"type": "string"}}})

        async def execute(self, args: dict[str, Any]) -> ToolResult:
            return ToolResult(ok=True, output=f"pong:{args.get('v', '')}")

    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    disp.register(_PingTool())
    fake_runtime = SimpleNamespace(
        paths=SimpleNamespace(root=tmp_path / "profiles" / "default"),
        tool_dispatcher=disp,
    )
    svc = DashboardService()

    async def _fake_get_runtime():
        return fake_runtime

    monkeypatch.setattr(svc, "get_runtime", _fake_get_runtime)
    app = create_dashboard_app(service=svc)
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    g1 = client.get("/api/playbooks")
    assert g1.status_code == 200
    assert len(g1.json()["templates"]) == len(BUILTIN_TEMPLATES)

    p1 = client.post("/api/playbooks", json={
        "name": "ping-flow",
        "variables": {"v": "default"},
        "steps": [{"id": "s1", "kind": "tool", "tool": "ping_tool", "args": {"v": "{{vars.v}}"}}],
    })
    assert p1.status_code == 200

    run_res = client.post("/api/playbooks/ping-flow/run", json={"variables": {"v": "ok42"}})
    assert run_res.status_code == 200
    assert run_res.json()["status"] == "completed"
    assert run_res.json()["final_output"] == "pong:ok42"

    hist_res = client.get("/api/playbooks/ping-flow/history")
    assert hist_res.status_code == 200
    assert len(hist_res.json()["runs"]) == 1

    del_res = client.delete("/api/playbooks/ping-flow")
    assert del_res.status_code == 200
