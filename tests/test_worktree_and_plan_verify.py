from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

from hermclaw.brain.agent_loop import select_tools_for_query
from hermclaw.brain.plan_verify import PlanVerifyEngine
from hermclaw.brain.transports.fake import FakeTransport, text_response, tool_call_response
from hermclaw.config import load_config
from hermclaw.runtime import build_agent_runtime
from hermclaw.tools.base import ToolSpec
from hermclaw.tools.delegate_tool import DelegateTool, _registry
from hermclaw.tools.plan_verify_tool import PlanVerifyTool
from hermclaw.tools.worktree import WorktreeManager


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True, capture_output=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True, capture_output=True)


async def test_worktree_spawn_diff_merge_and_conflict_discard(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt_mgr = WorktreeManager(tmp_path / "worktrees")

    async def worker(prompt: str, working_dir: str = "") -> str:
        target = Path(working_dir) / "app.py"
        if "first" in prompt:
            target.write_text("VALUE = 42\n", encoding="utf-8")
        else:
            target.write_text("VALUE = 999\n", encoding="utf-8")
        return f"Updated in {working_dir}"

    tool = DelegateTool(agent_factory=worker, worktree_manager=wt_mgr, default_repo_path=str(repo))

    # Spawn two competing isolated worktrees on the same repo
    s1 = await tool.execute({"action": "spawn", "prompt": "first edit", "isolate_worktree": True})
    s2 = await tool.execute({"action": "spawn", "prompt": "second edit", "isolate_worktree": True})
    assert s1.ok and s2.ok
    tid1 = s1.metadata["task_id"]
    tid2 = s2.metadata["task_id"]

    for tid in (tid1, tid2):
        if tid in _registry._running:
            await asyncio.wait_for(_registry._running[tid], timeout=5.0)

    # Main repo untouched while both edits live strictly inside isolated worktrees
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    diff1 = await tool.execute({"action": "diff", "task_id": tid1})
    assert diff1.ok and "app.py" in diff1.output and "42" in diff1.output

    # Merge first cleanly into main repo
    merge1 = await tool.execute({"action": "merge", "task_id": tid1, "commit_message": "apply first"})
    assert merge1.ok
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"

    # Second hits conflict cleanly without corrupting main repo, then discard cleans up
    merge2 = await tool.execute({"action": "merge", "task_id": tid2})
    assert not merge2.ok
    assert "app.py" in (merge2.metadata or {}).get("conflicts", [])
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"

    disc2 = await tool.execute({"action": "discard", "task_id": tid2})
    assert disc2.ok
    assert wt_mgr.get(tid2) is None


async def test_runtime_worktree_subagent_scopes_relative_file_tools(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path / ".hc"))
    monkeypatch.setenv("OLLAMA_API_KEY", "test-key")
    repo = tmp_path / "project"
    _init_git_repo(repo)

    cfg = load_config(tmp_path / ".hc" / "hermclaw.yaml").config
    assert cfg is not None
    rt = await build_agent_runtime("wt_prof", cfg)
    try:
        # Subagent writes a relative path 'feature.py' -> must land inside worktree, NOT parent repo
        rt.agent.transport = FakeTransport(responses=[
            tool_call_response("file_write", {"path": "feature.py", "content": "def hi():\n    return 'ok'\n"}),
            text_response("Wrote feature.py in isolated worktree"),
        ])
        delegate = rt.tool_dispatcher._tools["delegate"]
        res = await delegate.execute({
            "action": "spawn",
            "prompt": "Create feature.py",
            "isolate_worktree": True,
            "repo_path": str(repo),
        })
        assert res.ok
        tid = res.metadata["task_id"]
        if tid in _registry._running:
            await asyncio.wait_for(_registry._running[tid], timeout=5.0)

        wt_path = Path(res.metadata["worktree_path"])
        assert (wt_path / "feature.py").exists()
        assert not (repo / "feature.py").exists()

        merged = await delegate.execute({"action": "merge", "task_id": tid})
        assert merged.ok
        assert (repo / "feature.py").exists()
    finally:
        await rt.aclose()


async def test_plan_verify_self_corrects_on_lsp_and_test_retry(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    attempts = {"count": 0}

    async def agent_exec(prompt: str, working_dir: str = "") -> str:
        attempts["count"] += 1
        target = Path(working_dir) / "app.py"
        if attempts["count"] == 1:
            # Introduce syntax error first
            target.write_text("def broken(:\n    pass\n", encoding="utf-8")
            return "First buggy attempt"
        # Self-correct when given LSP diagnostics
        assert "SyntaxError" in prompt or "Error" in prompt
        target.write_text("VALUE = 100\nassert VALUE == 100\n", encoding="utf-8")
        return "Fixed attempt"

    tool = PlanVerifyTool(agent_executor=agent_exec, default_workspace=str(repo))
    res = await tool.execute({
        "action": "execute",
        "goal": "Update app.py VALUE to 100",
        "steps": ["Update VALUE to 100 in app.py"],
        "test_command": f'"{sys.executable}" app.py',
        "max_retries": 2,
        "auto_rollback": True,
    })
    assert res.ok, res.error or res.output
    assert attempts["count"] == 2
    assert (repo / "app.py").read_text(encoding="utf-8").startswith("VALUE = 100")


async def test_plan_verify_auto_rollback_preserves_preexisting_dirty_work(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "user_wip.py").write_text("WIP = 'initial'\n", encoding="utf-8")
    subprocess.run(["git", "add", "user_wip.py"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add wip file"], cwd=str(repo), check=True, capture_output=True)
    # Pre-existing uncommitted edit by user before plan starts
    (repo / "user_wip.py").write_text("WIP = 'user-unsaved-edit'\n", encoding="utf-8")

    async def bad_agent(prompt: str, working_dir: str = "") -> str:
        ws = Path(working_dir)
        (ws / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
        (ws / "user_wip.py").write_text("WIP = 'clobbered'\n", encoding="utf-8")
        (ws / "temp_garbage.py").write_text("X = 1\n", encoding="utf-8")
        return "Broke everything"

    tool = PlanVerifyTool(agent_executor=bad_agent, default_workspace=str(repo))
    res = await tool.execute({
        "action": "execute",
        "goal": "Attempt failing refactor",
        "steps": ["Modify files"],
        "test_command": f'"{sys.executable}" -c "import sys; sys.exit(1)"',
        "max_retries": 1,
        "auto_rollback": True,
    })
    assert not res.ok
    assert res.metadata["rolled_back"] is True
    assert res.metadata["status"] == "rolled_back"
    # Clean tracked file reverted, newly created file removed, pre-existing user edit preserved!
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (repo / "temp_garbage.py").exists()
    assert (repo / "user_wip.py").read_text(encoding="utf-8") == "WIP = 'user-unsaved-edit'\n"


async def test_plan_verify_isolated_worktree_auto_merge(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    wt_mgr = WorktreeManager(tmp_path / "worktrees")

    async def good_agent(prompt: str, working_dir: str = "") -> str:
        (Path(working_dir) / "app.py").write_text("VALUE = 777\n", encoding="utf-8")
        return "Done"

    tool = PlanVerifyTool(
        agent_executor=good_agent,
        default_workspace=str(repo),
        worktree_manager=wt_mgr,
    )
    res = await tool.execute({
        "action": "execute",
        "goal": "Set VALUE to 777 in isolation",
        "steps": ["Write VALUE = 777"],
        "test_command": f'"{sys.executable}" -c "import app; assert app.VALUE == 777"',
        "isolate_worktree": True,
        "auto_merge": True,
    })
    assert res.ok, res.error or res.output
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 777\n"
    assert wt_mgr.list_sessions() == []


def test_tool_selection_discovers_plan_verify_and_delegate() -> None:
    empty_params = {"type": "object", "properties": {}}
    specs = [
        ToolSpec(name="shell", description="shell", parameters=empty_params),
        ToolSpec(name="file_read", description="read", parameters=empty_params),
        ToolSpec(name="file_write", description="write", parameters=empty_params),
        ToolSpec(name="web_search", description="web", parameters=empty_params),
        ToolSpec(name="delegate", description="delegate worktree", parameters=empty_params),
        ToolSpec(name="plan_verify", description="plan and verify code changes", parameters=empty_params),
    ]
    selected = {s.name for s in select_tools_for_query(specs, "plan and verify tests in an isolated worktree")}
    assert "plan_verify" in selected
    assert "delegate" in selected
