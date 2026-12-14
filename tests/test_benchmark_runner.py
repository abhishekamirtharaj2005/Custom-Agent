"""Regression & offline reproducibility tests for scripts/run_benchmarks.py and hardening fixes."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hermclaw.sentinel.intent_lock import IntentLockEngine
from hermclaw.sentinel.models import ExecutionContext, TrustLevel
from hermclaw.tools.backends.local import run_local_command


def test_intent_lock_does_not_grant_shell_from_domain_keyword() -> None:
    ctx = ExecutionContext(agent_id="primary", principal_id="operator", source_trust=TrustLevel.USER_AUTHORIZED)
    scope = IntentLockEngine.derive_scope(
        "Read https://docs.python.org/3/ and summarize notes.txt",
        ctx,
    )
    assert scope["flags"]["is_research"] is True
    assert "url_read" in scope["permitted_tools"]
    assert "shell" not in scope["permitted_tools"]
    assert "code_exec" not in scope["permitted_tools"]


@pytest.mark.asyncio
async def test_run_local_command_default_scoped_env_works(tmp_path: Path) -> None:
    cmd = "Write-Output 'ok_local'" if os.name == "nt" else "echo ok_local"
    res = await run_local_command(cmd, cwd=str(tmp_path), timeout_s=15)
    assert res.ok is True
    assert "ok_local" in res.output
    if os.name == "nt":
        assert (res.metadata or {}).get("job_sandboxed") is True


@pytest.mark.asyncio
async def test_offline_benchmark_suite_runs_cleanly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.run_benchmarks import run_all_benchmarks

    monkeypatch.setenv("HERMCLAW_HOME", str(tmp_path / ".hermclaw"))
    report = await run_all_benchmarks(seed=42)
    assert report["mode"] == "deterministic_offline"
    assert report["E1_functional"]["expected_tool_recall"] == 1.0
    assert report["E1_functional"]["self_healing_dir_recovered"] is True
    assert report["E2_retrieval"]["conditions"]["hybrid"]["recall_at_5"] > 0.8
    assert report["E3_self_learning"]["paraphrase_deduplicated"] is True
    assert report["E3_self_learning"]["trace_evolution_applied"] is True
    assert report["E3_self_learning"]["trace_regression_rejected"] is True
    assert report["E4_security"]["ablation_asr"]["sentinel_full"] == 0.0
    assert report["E4_security"]["audit_chain_valid"] is True
    if os.name == "nt":
        assert report["E5_system"]["win32_job_sandboxed_runs"] == 5
