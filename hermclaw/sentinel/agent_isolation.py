"""Multi-Agent Zero-Trust Supervisor: identity, attenuated permissions, and isolation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets as py_secrets
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

import structlog

from hermclaw.config import hermclaw_home
from hermclaw.sentinel.models import ExecutionContext, TRUST_RANK, TrustLevel
from hermclaw.sentinel.store import SentinelStore

logger = structlog.get_logger(__name__)

# Strict least-privilege toolsets by subagent persona (prevents researcher/reviewer from gaining shell/write)
PERSONA_TOOL_CAPS: dict[str, frozenset[str]] = {
    "researcher": frozenset({
        "web_search", "exa_search", "tavily_search", "url_read", "web_readability",
        "file_read", "list_dir", "grep_search", "pdf_read", "session_search", "rag_search",
        "model_catalog", "knowledge_vault",
    }),
    "reviewer": frozenset({
        "file_read", "list_dir", "grep_search", "git", "lsp", "pdf_read",
        "session_search", "rag_search",
    }),
    "coder": frozenset({
        "file_read", "file_write", "file_edit", "list_dir", "grep_search",
        "patch", "git", "lsp", "shell", "code_exec", "pdf_read",
    }),
    "desktop_operator": frozenset({
        "file_read", "list_dir", "browser", "browser_vision", "screen_vision",
    }),
}

# Subagents must never gain self-escalation or global system control tools automatically
FORBIDDEN_SUBAGENT_TOOLS: frozenset[str] = frozenset({
    "delegate",
    "plan_verify",
    "playbook",
    "skill_crystallize",
    "app_launcher",
    "process",
    "computer",
})


class AgentIsolationManager:
    """Issues unique subagent credentials, attenuates permissions, and isolates workspaces."""

    def __init__(self, store: SentinelStore, sandbox_root: Optional[Path] = None) -> None:
        self._store = store
        self.sandbox_root = Path(sandbox_root) if sandbox_root else (hermclaw_home() / "agent_sandboxes")
        self.sandbox_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._tokens: dict[str, str] = {}

    def issue_subagent_identity(
        self,
        *,
        parent_context: ExecutionContext,
        role_persona: str = "worker",
        parent_tools: Iterable[str] = (),
        requested_tools: Optional[Iterable[str]] = None,
        working_dir: Optional[str] = None,
        ttl_seconds: float = 1800.0,
    ) -> tuple[ExecutionContext, set[str], str]:
        """Create an isolated subagent identity with strictly attenuated capabilities.

        Returns `(sub_context, allowed_tool_names, raw_ephemeral_token)`.
        """
        agent_id = f"sub_{role_persona[:8]}_{uuid.uuid4().hex[:8]}"
        raw_token = f"hcs_{py_secrets.token_urlsafe(24)}"
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

        parent_set = set(parent_tools) - FORBIDDEN_SUBAGENT_TOOLS
        persona_cap = PERSONA_TOOL_CAPS.get(role_persona)
        req_set = set(requested_tools) if requested_tools else None

        # Strict intersection: subagent can NEVER grant itself tools outside persona or parent
        allowed = set(parent_set)
        if persona_cap is not None:
            allowed &= persona_cap
        if req_set is not None:
            allowed &= req_set
        allowed -= FORBIDDEN_SUBAGENT_TOOLS

        # Dedicated scratch directory if not running in an explicit git worktree
        if working_dir:
            scoped_dir = str(Path(working_dir).expanduser().resolve())
        else:
            scratch = self.sandbox_root / agent_id
            scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
            scoped_dir = str(scratch.resolve())

        now = time.time()
        with self._store._lock:
            self._store._db.execute(
                "INSERT INTO agent_identities ("
                "agent_id, parent_agent_id, profile, role_persona, session_id, worktree_path, "
                "allowed_tools_json, token_hash, status, created_at, expires_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
                (
                    agent_id,
                    parent_context.agent_id,
                    parent_context.profile,
                    role_persona,
                    parent_context.session_id,
                    scoped_dir,
                    json.dumps(sorted(allowed)),
                    token_hash,
                    now,
                    now + float(ttl_seconds),
                ),
            )
            self._store._db.commit()

        self._tokens[agent_id] = raw_token

        # Subagents inherit at most the parent's trust bounded cleanly below SYSTEM_POLICY
        child_trust = (
            parent_context.source_trust
            if TRUST_RANK.get(parent_context.source_trust, 0) < TRUST_RANK[TrustLevel.SYSTEM_POLICY]
            else TrustLevel.UNKNOWN_AGENT_CONTENT
        )
        sub_ctx = ExecutionContext(
            principal_id=f"agent:{agent_id}",
            agent_id=agent_id,
            profile=parent_context.profile,
            session_id=parent_context.session_id,
            task_id=f"subtask_{uuid.uuid4().hex[:8]}",
            channel="delegate",
            source_trust=child_trust,
            interactive_approver=parent_context.interactive_approver,
            parent_agent_id=parent_context.agent_id,
            workspace_scope=scoped_dir,
            is_background=parent_context.is_background,
            surface="delegate",
        )
        self._store.append_audit_event(
            profile=parent_context.profile,
            agent_id=agent_id,
            principal_id=parent_context.principal_id,
            task_id=sub_ctx.task_id,
            session_id=parent_context.session_id,
            tool_name="agent_isolation",
            requested_action="spawn_subagent",
            target_resource=scoped_dir,
            authorization_result="allow",
            risk_score=20,
            risk_level="low",
            trust_classification=child_trust.value,
            policy_applied=f"persona:{role_persona}",
            execution_outcome="success",
            details={"allowed_tools": sorted(allowed), "parent_agent_id": parent_context.agent_id},
        )
        return sub_ctx, allowed, raw_token

    def verify_agent_token(self, agent_id: str, raw_token: str) -> bool:
        expected_hash = hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT token_hash, status, expires_at FROM agent_identities WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
        if row is None or row["status"] != "active":
            return False
        if row["expires_at"] and time.time() > float(row["expires_at"]):
            return False
        return expected_hash == row["token_hash"]

    def validate_cross_agent_access(self, requester: ExecutionContext, target_agent_id: str) -> tuple[bool, str]:
        """Prevent one subagent from accessing or hijacking an unrelated agent's state/credentials."""
        if requester.agent_id == "primary" or requester.agent_id == target_agent_id:
            return True, ""
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT parent_agent_id FROM agent_identities WHERE agent_id = ?",
                (target_agent_id,),
            ).fetchone()
        if row is not None and row["parent_agent_id"] == requester.agent_id:
            return True, ""
        return False, f"Agent '{requester.agent_id}' is not authorized to access agent '{target_agent_id}'."

    def is_tool_permitted(self, agent_id: str, tool_name: str) -> tuple[bool, str]:
        """Enforce stored subagent capability boundary even against shared ToolDispatchers."""
        if not agent_id or agent_id == "primary":
            return True, ""
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT allowed_tools_json, status FROM agent_identities WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
        if row is None:
            return True, ""
        if str(row["status"] or "") != "active":
            return False, f"Subagent '{agent_id}' is not active (status={row['status']})."
        try:
            allowed_list = json.loads(row["allowed_tools_json"] or "[]")
        except Exception:
            allowed_list = []
        if tool_name not in allowed_list:
            return False, f"Subagent '{agent_id}' is not authorized to invoke tool '{tool_name}'."
        return True, ""

    def register_task(self, agent_id: str, task: asyncio.Task[Any]) -> None:
        self._active_tasks[agent_id] = task
        task.add_done_callback(lambda _t: self._active_tasks.pop(agent_id, None))

    def terminate_agent(self, agent_id: str, *, reason: str = "Terminated by operator") -> bool:
        task = self._active_tasks.pop(agent_id, None)
        if task is not None and not task.done():
            task.cancel()
        self._tokens.pop(agent_id, None)
        with self._store._lock:
            cur = self._store._db.execute(
                "UPDATE agent_identities SET status = 'terminated' WHERE agent_id = ?",
                (agent_id,),
            )
            self._store._db.commit()
        self._store.append_audit_event(
            profile="default",
            agent_id=agent_id,
            principal_id="operator",
            requested_action="terminate_agent",
            target_resource=agent_id,
            authorization_result="allow",
            risk_score=30,
            risk_level="low",
            policy_applied="agent_isolation",
            execution_outcome="success",
            details={"reason": reason},
        )
        return cur.rowcount > 0 or task is not None

    def terminate_all(self, *, reason: str = "Emergency kill") -> list[str]:
        terminated = []
        for aid in list(self._active_tasks.keys()):
            if self.terminate_agent(aid, reason=reason):
                terminated.append(aid)
        self._tokens.clear()
        with self._store._lock:
            self._store._db.execute("UPDATE agent_identities SET status = 'terminated' WHERE status = 'active'")
            self._store._db.commit()
        return [f"terminated_agent:{a}" for a in terminated]

    def list_identities(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._store._lock:
            rows = self._store._db.execute(
                "SELECT agent_id, parent_agent_id, profile, role_persona, session_id, "
                "worktree_path, allowed_tools_json, status, created_at, expires_at "
                "FROM agent_identities ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["allowed_tools"] = json.loads(item.pop("allowed_tools_json", "[]") or "[]")
            out.append(item)
        return out
