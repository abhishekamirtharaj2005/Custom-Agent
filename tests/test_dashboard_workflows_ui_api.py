"""Tests for Dashboard Workflows/Playbooks, Swarm Launcher, and Git Worktree Management endpoints + UI."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from fastapi.testclient import TestClient

from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher
from hermclaw.tools.delegate_tool import DelegateTool
from hermclaw.tools.worktree import WorktreeManager


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test User"], check=True, capture_output=True)
    (repo_dir / "README.md").write_text("# Root\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)


def test_workflows_tab_markup_and_js_served(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    app = create_dashboard_app(service=DashboardService())
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    html = client.get("/").text
    assert 'id="nav-workflows"' in html
    assert 'id="pane-workflows"' in html
    assert 'id="playbook-template-select"' in html
    assert 'id="swarm-mode-select"' in html
    assert 'id="worktrees-list-container"' in html

    js = client.get("/static/js/dashboard.js").text
    assert "setupWorkflowsHandlers" in js
    assert "loadWorkflowsAndSwarm" in js
    assert "runDashboardPlaybook" in js


def test_dashboard_swarm_and_worktree_lifecycle(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)

    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    wt_mgr = WorktreeManager(tmp_path / "worktrees")

    async def _worker(prompt: str, preferred_tools: Any = None, working_dir: Optional[str] = None) -> str:
        if "REVIEWER" in prompt:
            return "SWARM_SYNTHESIS_OK"
        if working_dir:
            name = "shard1.txt" if "Shard #1" in prompt else "shard2.txt"
            (Path(working_dir) / name).write_text(f"done:{name}\n", encoding="utf-8")
        return f"worker:{prompt[:40]}"

    dtool = DelegateTool(agent_factory=_worker, worktree_manager=wt_mgr, default_repo_path=str(repo))
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    disp.register(dtool)

    fake_runtime = SimpleNamespace(
        paths=SimpleNamespace(root=tmp_path / "profiles" / "default"),
        tool_dispatcher=disp,
    )
    svc = DashboardService()
    svc._runtime = fake_runtime

    async def _fake_get_runtime():
        return fake_runtime

    monkeypatch.setattr(svc, "get_runtime", _fake_get_runtime)
    app = create_dashboard_app(service=svc)
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})

    # 1. Swarm roles
    roles_res = client.get("/api/swarm/roles")
    assert roles_res.status_code == 200
    assert len(roles_res.json()["roles"]) >= 4

    # 2. Validation guard on empty swarm run
    bad_run = client.post("/api/swarm/run", json={"mode": "debate", "prompt": ""})
    assert bad_run.status_code == 400

    # 3. Map-reduce swarm creating 2 isolated git worktrees
    run_res = client.post("/api/swarm/run", json={
        "mode": "map_reduce",
        "prompt": "Generate two files",
        "subtasks": ["create shard 1", "create shard 2"],
        "isolate_worktree": True,
        "repo_path": str(repo),
    })
    assert run_res.status_code == 200, run_res.text
    meta = run_res.json()["metadata"]
    assert len(meta["shard_worktrees"]) == 2
    t1 = meta["shard_worktrees"][0]["task_id"]
    t2 = meta["shard_worktrees"][1]["task_id"]

    # 4. List worktrees -> inspect diff -> merge shard 1 -> discard shard 2
    wt_list = client.get("/api/worktrees")
    assert wt_list.status_code == 200
    wt_ids = {w["task_id"] for w in wt_list.json()["worktrees"]}
    assert {t1, t2}.issubset(wt_ids)

    diff_res = client.get(f"/api/worktrees/{t1}/diff")
    assert diff_res.status_code == 200
    assert "shard1.txt" in diff_res.json()["changed_files"]

    merge_res = client.post(f"/api/worktrees/{t1}/merge", json={"commit_message": "merge shard 1"})
    assert merge_res.status_code == 200
    assert (repo / "shard1.txt").exists()

    disc_res = client.delete(f"/api/worktrees/{t2}")
    assert disc_res.status_code == 200
    assert not (repo / "shard2.txt").exists()
