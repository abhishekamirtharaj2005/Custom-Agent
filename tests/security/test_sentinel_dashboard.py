"""Phase 5 Security & API Integration Tests for SENTINEL Dashboard & UI."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hermclaw.config import load_config
from hermclaw.dashboard.sentinel_api import get_or_create_sentinel
from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService
from hermclaw.sentinel.models import ExecutionContext, TrustLevel, use_execution_context


def _setup_app(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("hermclaw.dashboard.service.hermclaw_home", lambda: tmp_path)
    monkeypatch.delenv("HERMCLAW_DASHBOARD_TOKEN", raising=False)
    cfg_path = tmp_path / "hermclaw.yaml"
    load_config(cfg_path)
    svc = DashboardService(config_path=cfg_path, profile="default")
    app = create_dashboard_app(config_path=cfg_path, profile="default", service=svc)
    token = app.state.token_getter()
    return app, svc, token


def test_dashboard_fail_closed_auth_cors_and_cswsh(tmp_path: Path, monkeypatch) -> None:
    app, _svc, token = _setup_app(tmp_path, monkeypatch)

    anon = TestClient(app)
    assert anon.get("/").status_code == 200
    assert anon.get("/api/auth/status").json() == {"auth_required": True, "authenticated": False}

    # Protected API routes fail closed without token
    for route in ("/api/overview", "/api/config", "/api/sentinel/status", "/api/artifacts"):
        r = anon.get(route)
        assert r.status_code == 401, f"{route} unexpectedly returned {r.status_code}"

    assert anon.post("/api/tools/execute", json={"tool_name": "shell", "arguments": {}}).status_code == 401

    # CORS must NOT return Access-Control-Allow-Origin: * for external origin
    cors_res = anon.options(
        "/api/sentinel/status",
        headers={"Origin": "https://attacker.example", "Access-Control-Request-Method": "GET"},
    )
    assert cors_res.headers.get("access-control-allow-origin") != "*"
    assert cors_res.headers.get("access-control-allow-origin") != "https://attacker.example"

    # WebSockets reject unauthenticated upgrades & cross-site Origins
    with pytest.raises(Exception):
        with anon.websocket_connect("/ws/sentinel"):
            pass
    with pytest.raises(Exception):
        with anon.websocket_connect(
            f"/ws/sentinel?token={token}",
            headers={"Origin": "https://attacker.example"},
        ):
            pass

    # HttpOnly session exchange unlocks access
    bad_login = anon.post("/api/auth/session", json={"token": "wrong-token"})
    assert bad_login.status_code == 401

    good_login = anon.post("/api/auth/session", json={"token": token})
    assert good_login.status_code == 200
    assert "hermclaw_session=" in (good_login.headers.get("set-cookie") or "")
    assert "httponly" in (good_login.headers.get("set-cookie") or "").lower()
    assert anon.get("/api/sentinel/status").status_code == 200


def test_dashboard_preview_signed_tokens_and_xss_hardening(tmp_path: Path, monkeypatch) -> None:
    app, svc, token = _setup_app(tmp_path, monkeypatch)
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})

    # Unsigned forged preview token pointing to tmp_path MUST be denied with 403
    forged = base64.urlsafe_b64encode(str(tmp_path).encode("utf-8")).decode("ascii").rstrip("=")
    assert client.get(f"/api/preview/{forged}/hermclaw.yaml").status_code == 403

    # Reading .env, .sentinel_key, or un-resolved external paths via /api/artifacts/content MUST fail closed (403)
    env_file = tmp_path / ".env"
    with env_file.open("a", encoding="utf-8") as fh:
        fh.write("\nSECRET=should_not_leak\n")
    assert client.get(f"/api/artifacts/content?path={env_file}").status_code == 403
    key_file = tmp_path / ".sentinel_key"
    assert client.get(f"/api/artifacts/content?path={key_file}").status_code == 403

    # UI static markup removes allow-same-origin from artifact iframe and includes SENTINEL deck
    html = client.get("/").text
    assert 'id="artifact-iframe"' in html
    iframe_line = next(ln for ln in html.splitlines() if 'id="artifact-iframe"' in ln)
    assert "allow-same-origin" not in iframe_line
    assert 'id="nav-sentinel"' in html
    assert 'id="pane-sentinel"' in html
    assert 'id="btn-topbar-kill-switch"' in html
    assert "/static/js/sentinel.js" in html


def test_sentinel_rest_and_ws_end_to_end_controls(tmp_path: Path, monkeypatch) -> None:
    app, svc, token = _setup_app(tmp_path, monkeypatch)
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    sen = get_or_create_sentinel(svc)

    # 1. Seed real Intent Lock, File Snapshot, Agent Identity, and Memory Revision
    ctx = ExecutionContext(
        agent_id="primary",
        principal_id="operator",
        session_id="sess_dash_1",
        task_id="task_dash_1",
        workspace_scope=str(tmp_path),
    )
    lock = sen.begin_task_lock(
        user_prompt="Inspect README and prepare notes",
        context=ctx,
        workspace=str(tmp_path),
        registered_tools=["file_read", "file_write", "web_search"],
    )

    target_file = tmp_path / "notes.txt"
    target_file.write_text("v1_safe_content", encoding="utf-8")
    with use_execution_context(ctx):
        snap_id = sen.reversible_engine.create_pre_snapshot(
            tool_name="file_write",
            args={"path": str(target_file), "content": "v2_overwritten"},
        )
    target_file.write_text("v2_overwritten", encoding="utf-8")
    sen.reversible_engine.finalize_snapshot(snap_id, ok=True)

    _sub_ctx, _allowed, _tok = sen.agent_isolation.issue_subagent_identity(
        parent_context=ctx,
        role_persona="researcher",
        parent_tools=["file_read", "web_search", "shell"],
        requested_tools=["file_read", "web_search"],
    )

    # Create memory revision via MemoryGuard
    paths = svc.pm.ensure_profile("default")
    paths.memory_md.write_text("initial trusted memory", encoding="utf-8")
    dna = sen.trust_dna.mint(
        source_type="user_prompt",
        origin="operator",
        trust_classification=TrustLevel.USER_AUTHORIZED,
        content="updated memory",
    )
    sen.memory_guard.record_version(
        record_id="memory_md",
        store_name="memory_md",
        profile="default",
        previous_content="initial trusted memory",
        new_content="updated memory",
        dna=dna,
        changed_by="operator",
    )
    paths.memory_md.write_text("updated memory", encoding="utf-8")

    # 2. Verify SENTINEL status & audit chain endpoints
    st = client.get("/api/sentinel/status").json()
    assert st["active"] is True
    assert st["audit_chain"]["valid"] is True
    assert st["counts"]["active_locks"] >= 1

    # 3. Intent lock list & revoke
    locks = client.get("/api/sentinel/intent-locks").json()
    assert any(l["lock_id"] == lock.lock_id and l["signature_valid"] for l in locks)
    assert client.post(f"/api/sentinel/intent-locks/{lock.lock_id}/revoke").status_code == 200

    # 4. Permission rule CRUD
    r_save = client.post(
        "/api/sentinel/permissions/rules",
        json={"effect": "deny", "tool_pattern": "shell", "resource_pattern": "*rm*", "priority": 10},
    )
    assert r_save.status_code == 200
    rule_id = r_save.json()["rule"]["rule_id"]
    rules = client.get("/api/sentinel/permissions/rules").json()
    assert any(r["rule_id"] == rule_id for r in rules)
    assert client.delete(f"/api/sentinel/permissions/rules/{rule_id}").status_code == 200

    # 5. Agents list & terminate + Recovery snapshot rollback
    agents = client.get("/api/sentinel/agents").json()
    assert len(agents) == 1
    sub_id = agents[0]["agent_id"]
    assert client.post(f"/api/sentinel/agents/{sub_id}/terminate").status_code == 200

    snaps = client.get("/api/sentinel/recovery/snapshots").json()
    assert any(s["snapshot_id"] == snap_id for s in snaps)
    rb_snap = client.post(f"/api/sentinel/recovery/snapshots/{snap_id}/rollback")
    assert rb_snap.status_code == 200
    assert target_file.read_text(encoding="utf-8") == "v1_safe_content"

    # 6. Memory history, quarantine, & rollback
    mem_hist = client.get("/api/sentinel/memory/history").json()
    assert len(mem_hist["revisions"]) >= 1
    rev_id = mem_hist["revisions"][0]["revision_id"]
    assert client.post("/api/sentinel/memory/memory_md/quarantine", json={"quarantined": True}).status_code == 200
    assert client.post("/api/sentinel/memory/rollback", json={"revision_id": rev_id}).status_code == 200
    assert paths.memory_md.read_text(encoding="utf-8") == "initial trusted memory"

    # 7. Emergency Kill Switch & Resume + Containment
    ks_on = client.post("/api/sentinel/emergency/kill-switch", json={"active": True, "reason": "Drill test"})
    assert ks_on.status_code == 200
    assert ks_on.json()["emergency"]["mode"] == "kill_switch"
    assert sen.emergency_controller.is_kill_switch_active is True

    ks_off = client.post("/api/sentinel/emergency/kill-switch", json={"active": False, "reason": "Drill done"})
    assert ks_off.status_code == 200
    assert ks_off.json()["emergency"]["mode"] == "normal"

    # 8. Agent cannot approve SENTINEL approval requests via spoofed decided_by
    spoof = client.post(
        "/api/sentinel/approvals/ap_fake/decide",
        json={"approved": True, "decided_by": "agent:primary"},
    )
    assert spoof.status_code == 403

    # 9. WebSocket /ws/sentinel receives initial snapshot + ping/pong
    with client.websocket_connect("/ws/sentinel") as ws:
        snap_msg = ws.receive_json()
        assert snap_msg["type"] == "sentinel_snapshot"
        assert snap_msg["status"]["active"] is True
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"


@pytest.mark.asyncio
async def test_live_approval_resolution_wakes_sentinel_waiter(tmp_path: Path, monkeypatch) -> None:
    app, svc, token = _setup_app(tmp_path, monkeypatch)
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    sen = get_or_create_sentinel(svc)
    sen.approval_timeout_seconds = 5.0

    ctx = ExecutionContext(agent_id="primary", principal_id="operator", workspace_scope=str(tmp_path))

    async def _wait_for_decision():
        from hermclaw.sentinel.models import GatewayDecision

        dec = GatewayDecision(
            allowed=False,
            decision="require_approval",
            operation="execute",
            target_resource="shell:dir",
            reason="Operator confirm",
            risk_score=45,
        )
        return await sen.request_human_approval(
            context=ctx,
            tool_name="shell",
            decision=dec,
            args={"command": "dir"},
        )

    task = asyncio.create_task(_wait_for_decision())
    await asyncio.sleep(0.05)

    approvals = client.get("/api/sentinel/approvals?status=pending").json()
    assert len(approvals) == 1
    ap_id = approvals[0]["approval_id"]

    dec_res = client.post(f"/api/sentinel/approvals/{ap_id}/decide", json={"approved": True})
    assert dec_res.status_code == 200

    approved, returned_id = await task
    assert approved is True
    assert returned_id == ap_id
