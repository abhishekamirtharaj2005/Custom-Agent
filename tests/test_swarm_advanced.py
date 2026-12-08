"""Tests for Parallel Map-Reduce Swarm, Adversarial Debate/Consensus, Wait/Cancel, and Per-Shard Worktrees."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any, Optional

import pytest

from hermclaw.brain.parallel_exec import is_call_read_only
from hermclaw.brain.swarm import SwarmOrchestrator
from hermclaw.tools.delegate_tool import DelegateTool
from hermclaw.tools.worktree import WorktreeManager


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test User"], check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Root\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)


@pytest.mark.asyncio
async def test_parallel_swarm_runs_workers_concurrently_and_synthesizes():
    active = 0
    max_active = 0
    captured: list[str] = []

    async def _fake_exec(prompt: str, tools: list[str], working_dir: Optional[str] = None) -> str:
        nonlocal active, max_active
        captured.append(prompt)
        if "REVIEWER" in prompt:
            assert "RES_OUT" in prompt and "COD_OUT" in prompt
            return "FINAL_SYNTHESIS_OK"
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.04)
        active -= 1
        return "RES_OUT" if "RESEARCHER" in prompt else "COD_OUT"

    orch = SwarmOrchestrator(agent_executor=_fake_exec)
    res = await orch.execute_parallel_swarm(
        task="Evaluate caching strategy",
        roles=["researcher", "coder", "reviewer"],
        max_concurrent=4,
    )

    assert res["mode"] == "parallel"
    assert res["shard_count"] == 2
    assert max_active == 2
    assert res["roles_executed"] == ["researcher", "coder", "reviewer"]
    assert res["final_synthesis"] == "FINAL_SYNTHESIS_OK"


@pytest.mark.asyncio
async def test_debate_swarm_multi_round_critique_and_consensus():
    seen_prompts: list[str] = []

    async def _fake_exec(prompt: str, tools: list[str]) -> str:
        seen_prompts.append(prompt)
        if "Debate Round 1" in prompt:
            return "Proposal A (SQLite)" if "RESEARCHER" in prompt else "Proposal B (Postgres)"
        if "Debate Round 2" in prompt:
            if "RESEARCHER" in prompt:
                assert "Proposal B (Postgres)" in prompt
                return "Refined A acknowledging Postgres"
            assert "Proposal A (SQLite)" in prompt
            return "Refined B acknowledging SQLite"
        assert "Refined A acknowledging Postgres" in prompt
        assert "Refined B acknowledging SQLite" in prompt
        return "CONSENSUS_DECISION"

    orch = SwarmOrchestrator(agent_executor=_fake_exec)
    res = await orch.execute_debate_swarm(
        task="Select persistence layer",
        roles=["researcher", "coder"],
        rounds=2,
    )

    assert res["mode"] == "debate"
    assert res["rounds"] == 2
    assert res["roles_executed"] == ["researcher", "coder", "reviewer"]
    assert res["final_synthesis"] == "CONSENSUS_DECISION"
    assert len(res["steps"]) == 5  # 2 round1 + 2 round2 + 1 consensus reviewer


@pytest.mark.asyncio
async def test_delegate_map_reduce_with_isolated_per_shard_worktrees(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    wt_root = tmp_path / "worktrees"

    async def _worker(prompt: str, preferred_tools: Any = None, working_dir: Optional[str] = None) -> str:
        if "REVIEWER" in prompt:
            return "ALL_SHARDS_VERIFIED"
        assert working_dir is not None
        wd = Path(working_dir)
        if "Shard #1" in prompt:
            (wd / "mod_a.py").write_text("A = 1\n", encoding="utf-8")
            return "Created mod_a.py"
        (wd / "mod_b.py").write_text("B = 2\n", encoding="utf-8")
        return "Created mod_b.py"

    mgr = WorktreeManager(wt_root)
    tool = DelegateTool(agent_factory=_worker, worktree_manager=mgr, default_repo_path=str(repo))

    res = await tool.execute({
        "action": "map_reduce",
        "prompt": "Implement independent modules",
        "subtasks": ["Write mod_a", "Write mod_b"],
        "isolate_worktree": True,
        "repo_path": str(repo),
    })

    assert res.ok is True, res.error
    shards = res.metadata["shard_worktrees"]
    assert len(shards) == 2
    assert shards[0]["task_id"] != shards[1]["task_id"]
    assert "mod_a.py" in shards[0]["changed_files"]
    assert "mod_b.py" in shards[1]["changed_files"]
    assert "ALL_SHARDS_VERIFIED" in res.output

    # Diff shard 1, merge shard 1 into repo, discard shard 2
    diff_res = await tool.execute({"action": "diff", "task_id": shards[0]["task_id"]})
    assert diff_res.ok is True
    assert "mod_a.py" in diff_res.output

    merge_res = await tool.execute({"action": "merge", "task_id": shards[0]["task_id"], "commit_message": "merge mod_a"})
    assert merge_res.ok is True, merge_res.error
    assert (repo / "mod_a.py").exists()
    assert not (repo / "mod_b.py").exists()

    disc_res = await tool.execute({"action": "discard", "task_id": shards[1]["task_id"]})
    assert disc_res.ok is True


@pytest.mark.asyncio
async def test_delegate_wait_cancel_and_read_only_classification():
    async def _factory(prompt: str) -> str:
        if "slow" in prompt:
            await asyncio.sleep(5.0)
            return "too_late"
        await asyncio.sleep(0.02)
        return f"done:{prompt}"

    tool = DelegateTool(agent_factory=_factory)

    assert is_call_read_only("delegate", {"action": "roles"}) is True
    assert is_call_read_only("delegate", {"action": "status"}) is True
    assert is_call_read_only("delegate", {"action": "list"}) is True
    assert is_call_read_only("delegate", {"action": "diff"}) is True
    assert is_call_read_only("delegate", {"action": "spawn"}) is False
    assert is_call_read_only("delegate", {"action": "map_reduce"}) is False

    s1 = await tool.execute({"action": "spawn", "prompt": "fast_one"})
    s2 = await tool.execute({"action": "spawn", "prompt": "fast_two"})
    s3 = await tool.execute({"action": "spawn", "prompt": "slow_task"})
    t1, t2, t3 = s1.metadata["task_id"], s2.metadata["task_id"], s3.metadata["task_id"]

    wait_res = await tool.execute({"action": "wait", "task_ids": [t1, t2], "timeout_s": 5.0})
    assert wait_res.ok is True
    statuses = {item["task_id"]: item["status"] for item in wait_res.metadata["tasks"]}
    assert statuses == {t1: "completed", t2: "completed"}

    cancel_res = await tool.execute({"action": "cancel", "task_id": t3})
    assert cancel_res.ok is True
    assert cancel_res.metadata["status"] == "cancelled"

    col_res = await tool.execute({"action": "collect", "task_id": t3})
    assert col_res.ok is False
    assert "cancelled" in (col_res.error or "").lower()
