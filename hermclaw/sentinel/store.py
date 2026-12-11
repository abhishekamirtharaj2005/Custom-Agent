"""Persistent SQLite WAL security store and tamper-evident hash-chained audit ledger."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import re
import secrets as py_secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.config import hermclaw_home
from hermclaw.security.secrets import redact, scrub_string
from hermclaw.sentinel.models import ApprovalRequest, IntentLock, PermissionRule

logger = structlog.get_logger(__name__)

_SENTINEL_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sentinel_audit_log (
    seq INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    timestamp TEXT NOT NULL,
    profile TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    task_id TEXT,
    session_id TEXT,
    tool_name TEXT,
    requested_action TEXT NOT NULL,
    target_resource TEXT,
    authorization_result TEXT NOT NULL,
    risk_score INTEGER DEFAULT 0,
    risk_level TEXT DEFAULT 'normal',
    trust_classification TEXT,
    trust_provenance_json TEXT DEFAULT '{}',
    policy_applied TEXT,
    approval_id TEXT,
    execution_outcome TEXT NOT NULL,
    details_json TEXT DEFAULT '{}',
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL UNIQUE
);

CREATE TRIGGER IF NOT EXISTS prevent_audit_update
BEFORE UPDATE ON sentinel_audit_log
BEGIN
    SELECT RAISE(ABORT, 'SENTINEL: audit log is append-only; UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS prevent_audit_delete
BEFORE DELETE ON sentinel_audit_log
BEGIN
    SELECT RAISE(ABORT, 'SENTINEL: audit log is append-only; DELETE forbidden');
END;

CREATE INDEX IF NOT EXISTS idx_saudit_ts ON sentinel_audit_log(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_saudit_task ON sentinel_audit_log(task_id, agent_id);
CREATE INDEX IF NOT EXISTS idx_saudit_result ON sentinel_audit_log(authorization_result, risk_level);

CREATE TABLE IF NOT EXISTS intent_locks (
    lock_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    objective TEXT NOT NULL,
    permitted_tools_json TEXT NOT NULL,
    permitted_ops_json TEXT NOT NULL,
    prohibited_ops_json TEXT NOT NULL,
    allowed_paths_json TEXT NOT NULL,
    allowed_domains_json TEXT NOT NULL,
    source_trust TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    signature TEXT NOT NULL,
    revoked_reason TEXT
);

CREATE TABLE IF NOT EXISTS permission_rules (
    rule_id TEXT PRIMARY KEY,
    priority INTEGER NOT NULL DEFAULT 100,
    effect TEXT NOT NULL,
    principal_pattern TEXT NOT NULL,
    tool_pattern TEXT NOT NULL,
    action_pattern TEXT NOT NULL,
    resource_pattern TEXT NOT NULL,
    conditions_json TEXT DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL
);

CREATE TABLE IF NOT EXISTS agent_identities (
    agent_id TEXT PRIMARY KEY,
    parent_agent_id TEXT,
    profile TEXT NOT NULL,
    role_persona TEXT NOT NULL,
    session_id TEXT,
    worktree_path TEXT,
    allowed_tools_json TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    expires_at REAL
);

CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id TEXT PRIMARY KEY,
    task_id TEXT,
    agent_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    action TEXT NOT NULL,
    target_resource TEXT,
    args_summary_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    risk_score INTEGER NOT NULL,
    diff_preview TEXT,
    reversible INTEGER NOT NULL DEFAULT 0,
    requires_pin INTEGER NOT NULL DEFAULT 0,
    pin_category TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_by TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    decided_at REAL
);

CREATE TABLE IF NOT EXISTS security_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS security_incidents (
    incident_id TEXT PRIMARY KEY,
    timestamp REAL NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    task_id TEXT,
    tool_name TEXT,
    risk_score INTEGER NOT NULL,
    description TEXT NOT NULL,
    evidence_json TEXT DEFAULT '{}',
    containment_action TEXT,
    resolved INTEGER NOT NULL DEFAULT 0,
    resolved_by TEXT,
    resolved_at REAL
);

CREATE TABLE IF NOT EXISTS emergency_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL DEFAULT 'normal',
    reason TEXT DEFAULT '',
    triggered_by TEXT DEFAULT '',
    network_locked INTEGER NOT NULL DEFAULT 0,
    memory_frozen INTEGER NOT NULL DEFAULT 0,
    suspended_tools_json TEXT DEFAULT '[]',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS recovery_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    task_id TEXT,
    agent_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    action_type TEXT NOT NULL,
    target_path TEXT NOT NULL,
    backup_path TEXT,
    pre_hash TEXT,
    post_hash TEXT,
    reversible INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'staged',
    preview_diff TEXT,
    created_at REAL NOT NULL,
    rolled_back_at REAL
);

CREATE TABLE IF NOT EXISTS memory_provenance (
    record_id TEXT PRIMARY KEY,
    store_name TEXT NOT NULL,
    profile TEXT NOT NULL,
    trust_classification TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    origin TEXT NOT NULL,
    parent_refs_json TEXT DEFAULT '[]',
    content_hash TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    taint_flags_json TEXT DEFAULT '[]',
    quarantined INTEGER NOT NULL DEFAULT 0,
    approved_by TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_revisions (
    revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT NOT NULL,
    store_name TEXT NOT NULL,
    profile TEXT NOT NULL,
    version INTEGER NOT NULL,
    previous_content TEXT,
    new_content TEXT NOT NULL,
    previous_hash TEXT,
    new_hash TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_task_authorizations (
    job_key TEXT PRIMARY KEY,
    prompt_hash TEXT NOT NULL,
    schedule_spec TEXT NOT NULL,
    authorized_by TEXT NOT NULL,
    pin_verified INTEGER NOT NULL DEFAULT 0,
    signature TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


def _apply_owner_only_perms(path: Path) -> None:
    try:
        if path.exists():
            os.chmod(path, 0o600)
    except OSError:
        pass


def _collect_secret_literals() -> list[str]:
    """Gather configured secret literals from environment for log scrubbing."""
    secrets_list: list[str] = []
    markers = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "BEARER")
    for k, v in os.environ.items():
        if not v or len(v) < 6:
            continue
        upper = k.upper()
        if any(m in upper for m in markers):
            secrets_list.append(v)
    return secrets_list


_INLINE_SECRET_RE = re.compile(
    r"\b(?:sk-(?:ant|proj|svcacct)?-[A-Za-z0-9_-]{12,}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16})\b"
)


def sanitize_for_log(payload: Any) -> Any:
    """Recursively redact sensitive dict keys AND scrub known secret literals."""
    redacted = redact(payload)
    secret_vals = _collect_secret_literals()
    if isinstance(redacted, str):
        scrubbed = scrub_string(redacted, secret_vals)
        return _INLINE_SECRET_RE.sub("***REDACTED***", scrubbed)
    if isinstance(redacted, dict):
        return {k: sanitize_for_log(v) for k, v in redacted.items()}
    if isinstance(redacted, list):
        return [sanitize_for_log(item) for item in redacted]
    return redacted


class SentinelStore:
    """Thread-safe SQLite WAL backend and cryptographic hash-chain ledger for SENTINEL."""

    def __init__(self, db_path: Optional[Path] = None, key_path: Optional[Path] = None) -> None:
        base_dir = hermclaw_home()
        self.db_path = Path(db_path) if db_path is not None else (base_dir / "sentinel.db")
        self.key_path = Path(key_path) if key_path is not None else (self.db_path.parent / ".sentinel_key")
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._hmac_key = self._load_or_create_key()
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SENTINEL_SCHEMA)
        self._migrate_schema()
        self._ensure_emergency_row()
        _apply_owner_only_perms(self.db_path)

    def _migrate_schema(self) -> None:
        migrations = (
            "ALTER TABLE approval_requests ADD COLUMN requires_pin INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE approval_requests ADD COLUMN pin_category TEXT",
        )
        with self._lock:
            for ddl in migrations:
                try:
                    self._db.execute(ddl)
                except sqlite3.OperationalError:
                    pass
            self._db.commit()

    def _load_or_create_key(self) -> bytes:
        with self._lock:
            if self.key_path.exists():
                raw = self.key_path.read_text(encoding="utf-8").strip()
                if raw:
                    return bytes.fromhex(raw)
            key = py_secrets.token_bytes(32)
            self.key_path.write_text(key.hex(), encoding="utf-8")
            _apply_owner_only_perms(self.key_path)
            return key

    def _ensure_emergency_row(self) -> None:
        with self._lock:
            row = self._db.execute("SELECT id FROM emergency_state WHERE id = 1").fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO emergency_state (id, mode, reason, triggered_by, network_locked, memory_frozen, suspended_tools_json, updated_at) "
                    "VALUES (1, 'normal', '', '', 0, 0, '[]', ?)",
                    (time.time(),),
                )
                self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def sign_payload(self, data: dict[str, Any]) -> str:
        """Compute keyed HMAC-SHA256 signature over canonical JSON."""
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hmac.new(self._hmac_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    def verify_payload(self, data: dict[str, Any], signature: str) -> bool:
        """Verify HMAC-SHA256 signature using constant-time comparison."""
        if not signature:
            return False
        expected = self.sign_payload(data)
        return hmac.compare_digest(expected, signature)

    # ------------------------------------------------------------------
    # Append-Only Hash-Chained Audit Log
    # ------------------------------------------------------------------

    def _compute_entry_hash(self, record: dict[str, Any], prev_hash: str) -> str:
        canonical = json.dumps(
            {"prev_hash": prev_hash, "record": record},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hmac.new(self._hmac_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    def append_audit_event(
        self,
        *,
        profile: str,
        agent_id: str,
        principal_id: str,
        requested_action: str,
        authorization_result: str,
        execution_outcome: str,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        target_resource: Optional[str] = None,
        risk_score: int = 0,
        risk_level: str = "normal",
        trust_classification: Optional[str] = None,
        trust_provenance: Optional[dict[str, Any]] = None,
        policy_applied: str = "",
        approval_id: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
        event_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Append a secret-scrubbed, HMAC hash-chained audit record."""
        evt_id = event_id or f"evt_{uuid.uuid4().hex[:14]}"
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        clean_details = sanitize_for_log(details or {})
        clean_prov = sanitize_for_log(trust_provenance or {})
        clean_target = sanitize_for_log(target_resource or "") if target_resource else None
        prov_json = json.dumps(clean_prov, sort_keys=True, separators=(",", ":"))
        details_json = json.dumps(clean_details, sort_keys=True, separators=(",", ":"))

        with self._lock:
            last = self._db.execute(
                "SELECT seq, entry_hash FROM sentinel_audit_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            next_seq = (int(last["seq"]) + 1) if last is not None else 1
            prev_hash = str(last["entry_hash"]) if last is not None else "GENESIS"

            hash_body = {
                "seq": next_seq,
                "event_id": evt_id,
                "timestamp": ts,
                "profile": profile,
                "agent_id": agent_id,
                "principal_id": principal_id,
                "task_id": task_id,
                "session_id": session_id,
                "tool_name": tool_name,
                "requested_action": requested_action,
                "target_resource": clean_target,
                "authorization_result": authorization_result,
                "risk_score": int(risk_score),
                "risk_level": risk_level,
                "trust_classification": trust_classification,
                "trust_provenance_json": prov_json,
                "policy_applied": policy_applied,
                "approval_id": approval_id,
                "execution_outcome": execution_outcome,
                "details_json": details_json,
            }
            entry_hash = self._compute_entry_hash(hash_body, prev_hash)

            self._db.execute(
                "INSERT INTO sentinel_audit_log ("
                "seq, event_id, timestamp, profile, agent_id, principal_id, task_id, session_id, "
                "tool_name, requested_action, target_resource, authorization_result, risk_score, "
                "risk_level, trust_classification, trust_provenance_json, policy_applied, "
                "approval_id, execution_outcome, details_json, prev_hash, entry_hash"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    next_seq,
                    evt_id,
                    ts,
                    profile,
                    agent_id,
                    principal_id,
                    task_id,
                    session_id,
                    tool_name,
                    requested_action,
                    clean_target,
                    authorization_result,
                    int(risk_score),
                    risk_level,
                    trust_classification,
                    prov_json,
                    policy_applied,
                    approval_id,
                    execution_outcome,
                    details_json,
                    prev_hash,
                    entry_hash,
                ),
            )
            self._db.commit()
            hash_body["prev_hash"] = prev_hash
            hash_body["entry_hash"] = entry_hash
            return hash_body

    def query_audit_events(
        self,
        *,
        limit: int = 100,
        authorization_result: Optional[str] = None,
        risk_level: Optional[str] = None,
        tool_name: Optional[str] = None,
        agent_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if authorization_result:
            conditions.append("authorization_result = ?")
            params.append(authorization_result)
        if risk_level:
            conditions.append("risk_level = ?")
            params.append(risk_level)
        if tool_name:
            conditions.append("tool_name = ?")
            params.append(tool_name)
        if agent_id:
            conditions.append("agent_id = ?")
            params.append(agent_id)
        if task_id:
            conditions.append("task_id = ?")
            params.append(task_id)

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM sentinel_audit_log {where} ORDER BY seq DESC LIMIT ?",
                params,
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["trust_provenance"] = json.loads(item.pop("trust_provenance_json", "{}") or "{}")
            item["details"] = json.loads(item.pop("details_json", "{}") or "{}")
            out.append(item)
        return out

    def verify_audit_chain(self) -> dict[str, Any]:
        """Verify sequential continuity and HMAC cryptographic links across all audit records."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM sentinel_audit_log ORDER BY seq ASC"
            ).fetchall()

        expected_prev = "GENESIS"
        expected_seq = 1
        verified = 0
        for row in rows:
            r = dict(row)
            if r["seq"] != expected_seq or r["prev_hash"] != expected_prev:
                return {
                    "valid": False,
                    "total_events": len(rows),
                    "verified_to_seq": expected_seq - 1,
                    "mismatch_seq": r["seq"],
                    "reason": "Sequence gap or prev_hash link broken",
                }
            hash_body = {
                "seq": r["seq"],
                "event_id": r["event_id"],
                "timestamp": r["timestamp"],
                "profile": r["profile"],
                "agent_id": r["agent_id"],
                "principal_id": r["principal_id"],
                "task_id": r["task_id"],
                "session_id": r["session_id"],
                "tool_name": r["tool_name"],
                "requested_action": r["requested_action"],
                "target_resource": r["target_resource"],
                "authorization_result": r["authorization_result"],
                "risk_score": r["risk_score"],
                "risk_level": r["risk_level"],
                "trust_classification": r["trust_classification"],
                "trust_provenance_json": r["trust_provenance_json"],
                "policy_applied": r["policy_applied"],
                "approval_id": r["approval_id"],
                "execution_outcome": r["execution_outcome"],
                "details_json": r["details_json"],
            }
            computed = self._compute_entry_hash(hash_body, expected_prev)
            if not hmac.compare_digest(computed, r["entry_hash"]):
                return {
                    "valid": False,
                    "total_events": len(rows),
                    "verified_to_seq": expected_seq - 1,
                    "mismatch_seq": r["seq"],
                    "reason": "Entry HMAC mismatch (record tampered)",
                }
            expected_prev = r["entry_hash"]
            expected_seq += 1
            verified += 1

        return {
            "valid": True,
            "total_events": len(rows),
            "verified_to_seq": verified,
            "mismatch_seq": None,
        }

    def export_security_report(self, limit: int = 500) -> dict[str, Any]:
        """Export sanitized audit log, incidents, hash-chain proof, and signed HMAC receipt."""
        events = self.query_audit_events(limit=limit)
        incidents = self.list_incidents(limit=min(limit, 200))
        chain = self.verify_audit_chain()
        generated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        blocked_count = sum(1 for e in events if e.get("authorization_result") in ("deny", "contained"))
        open_inc = sum(1 for i in incidents if not i.get("resolved"))
        high_crit = sum(1 for e in events if int(e.get("risk_score") or 0) >= 60)

        payload_core = {
            "generated_at": generated_at,
            "chain_verification": chain,
            "summary": {
                "events_exported": len(events),
                "blocked_events": blocked_count,
                "high_or_critical_events": high_crit,
                "incidents_exported": len(incidents),
                "open_incidents": open_inc,
            },
            "incidents": incidents,
            "events": events,
        }
        canonical = json.dumps(payload_core, sort_keys=True, separators=(",", ":"), default=str)
        sig = hmac.new(self._hmac_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        return {**payload_core, "report_hmac_sha256": sig}

    @staticmethod
    def sanitize_csv_cell(value: Any) -> str:
        """Neutralize CSV/spreadsheet formula injection characters."""
        s = str("" if value is None else value)
        if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + s
        return s

    def export_security_report_csv(self, limit: int = 500) -> str:
        """Render a clean RFC-4180 CSV security report safe for spreadsheet tools."""
        import csv
        import io

        events = self.query_audit_events(limit=limit)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "seq",
            "timestamp_utc",
            "agent_id",
            "principal_id",
            "tool_name",
            "action",
            "target_resource",
            "decision",
            "risk_score",
            "risk_level",
            "trust_classification",
            "policy_applied",
            "outcome",
            "reason",
        ])
        for ev in events:
            ts = ev.get("timestamp")
            if isinstance(ts, (int, float)):
                iso_ts = datetime.datetime.fromtimestamp(float(ts), tz=datetime.timezone.utc).isoformat()
            else:
                iso_ts = str(ts or "")
            det = ev.get("details") or {}
            reason = det.get("human_summary") or det.get("reason") or det.get("error") or ""
            writer.writerow([
                self.sanitize_csv_cell(ev.get("seq")),
                self.sanitize_csv_cell(iso_ts),
                self.sanitize_csv_cell(ev.get("agent_id")),
                self.sanitize_csv_cell(ev.get("principal_id")),
                self.sanitize_csv_cell(ev.get("tool_name")),
                self.sanitize_csv_cell(ev.get("requested_action")),
                self.sanitize_csv_cell(ev.get("target_resource")),
                self.sanitize_csv_cell(ev.get("authorization_result")),
                self.sanitize_csv_cell(ev.get("risk_score")),
                self.sanitize_csv_cell(ev.get("risk_level")),
                self.sanitize_csv_cell(ev.get("trust_classification")),
                self.sanitize_csv_cell(ev.get("policy_applied")),
                self.sanitize_csv_cell(ev.get("execution_outcome")),
                self.sanitize_csv_cell(str(reason)[:300]),
            ])
        return buf.getvalue()

    # ------------------------------------------------------------------
    # Intent Locks Persistence
    # ------------------------------------------------------------------

    def save_intent_lock(self, lock: IntentLock) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO intent_locks ("
                "lock_id, session_id, task_id, profile, agent_id, principal_id, objective, "
                "permitted_tools_json, permitted_ops_json, prohibited_ops_json, "
                "allowed_paths_json, allowed_domains_json, source_trust, status, "
                "created_at, expires_at, signature, revoked_reason"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(lock_id) DO UPDATE SET "
                "permitted_tools_json=excluded.permitted_tools_json, "
                "permitted_ops_json=excluded.permitted_ops_json, "
                "prohibited_ops_json=excluded.prohibited_ops_json, "
                "allowed_paths_json=excluded.allowed_paths_json, "
                "allowed_domains_json=excluded.allowed_domains_json, "
                "status=excluded.status, expires_at=excluded.expires_at, "
                "signature=excluded.signature, revoked_reason=excluded.revoked_reason",
                (
                    lock.lock_id,
                    lock.session_id,
                    lock.task_id,
                    lock.profile,
                    lock.agent_id,
                    lock.principal_id,
                    lock.objective,
                    json.dumps(lock.permitted_tools),
                    json.dumps(lock.permitted_operations),
                    json.dumps(lock.prohibited_operations),
                    json.dumps(lock.allowed_paths),
                    json.dumps(lock.allowed_domains),
                    lock.source_trust.value,
                    lock.status,
                    lock.created_at,
                    lock.expires_at,
                    lock.signature,
                    lock.revoked_reason,
                ),
            )
            self._db.commit()

    def get_intent_lock(self, lock_id: str) -> Optional[IntentLock]:
        with self._lock:
            row = self._db.execute("SELECT * FROM intent_locks WHERE lock_id = ?", (lock_id,)).fetchone()
        if row is None:
            return None
        return self._row_to_intent_lock(dict(row))

    def list_intent_locks(
        self,
        *,
        active_only: bool = False,
        session_id: Optional[str] = None,
        limit: int = 50,
    ) -> list[IntentLock]:
        conds: list[str] = []
        params: list[Any] = []
        if active_only:
            conds.append("status = 'active' AND expires_at > ?")
            params.append(time.time())
        if session_id:
            conds.append("session_id = ?")
            params.append(session_id)
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        params.append(max(1, min(limit, 500)))
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM intent_locks {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_intent_lock(dict(r)) for r in rows]

    @staticmethod
    def _row_to_intent_lock(r: dict[str, Any]) -> IntentLock:
        return IntentLock(
            lock_id=r["lock_id"],
            session_id=r["session_id"],
            task_id=r["task_id"],
            profile=r["profile"],
            agent_id=r["agent_id"],
            principal_id=r["principal_id"],
            objective=r["objective"],
            permitted_tools=json.loads(r["permitted_tools_json"]),
            permitted_operations=json.loads(r["permitted_ops_json"]),
            prohibited_operations=json.loads(r["prohibited_ops_json"]),
            allowed_paths=json.loads(r["allowed_paths_json"]),
            allowed_domains=json.loads(r["allowed_domains_json"]),
            source_trust=r["source_trust"],
            status=r["status"],
            created_at=r["created_at"],
            expires_at=r["expires_at"],
            signature=r["signature"],
            revoked_reason=r["revoked_reason"],
        )

    # ------------------------------------------------------------------
    # Permission Rules & Approval Requests
    # ------------------------------------------------------------------

    def save_permission_rule(self, rule: PermissionRule) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO permission_rules ("
                "rule_id, priority, effect, principal_pattern, tool_pattern, "
                "action_pattern, resource_pattern, conditions_json, enabled, created_by, created_at, expires_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(rule_id) DO UPDATE SET "
                "priority=excluded.priority, effect=excluded.effect, principal_pattern=excluded.principal_pattern, "
                "tool_pattern=excluded.tool_pattern, action_pattern=excluded.action_pattern, "
                "resource_pattern=excluded.resource_pattern, conditions_json=excluded.conditions_json, "
                "enabled=excluded.enabled, expires_at=excluded.expires_at",
                (
                    rule.rule_id,
                    rule.priority,
                    rule.effect,
                    rule.principal_pattern,
                    rule.tool_pattern,
                    rule.action_pattern,
                    rule.resource_pattern,
                    json.dumps(rule.conditions),
                    1 if rule.enabled else 0,
                    rule.created_by,
                    rule.created_at,
                    rule.expires_at,
                ),
            )
            self._db.commit()

    def delete_permission_rule(self, rule_id: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM permission_rules WHERE rule_id = ?", (rule_id,))
            self._db.commit()
            return cur.rowcount > 0

    def list_permission_rules(self, *, enabled_only: bool = True) -> list[PermissionRule]:
        now = time.time()
        sql = "SELECT * FROM permission_rules "
        params: list[Any] = []
        if enabled_only:
            sql += "WHERE enabled = 1 AND (expires_at IS NULL OR expires_at > ?) "
            params.append(now)
        sql += "ORDER BY priority ASC, created_at ASC"
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [
            PermissionRule(
                rule_id=r["rule_id"],
                priority=r["priority"],
                effect=r["effect"],
                principal_pattern=r["principal_pattern"],
                tool_pattern=r["tool_pattern"],
                action_pattern=r["action_pattern"],
                resource_pattern=r["resource_pattern"],
                conditions=json.loads(r["conditions_json"] or "{}"),
                enabled=bool(r["enabled"]),
                created_by=r["created_by"],
                created_at=r["created_at"],
                expires_at=r["expires_at"],
            )
            for r in rows
        ]

    def save_approval_request(self, req: ApprovalRequest) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO approval_requests ("
                "approval_id, task_id, agent_id, tool_name, action, target_resource, "
                "args_summary_json, reason, risk_score, diff_preview, reversible, "
                "requires_pin, pin_category, status, decided_by, created_at, expires_at, decided_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(approval_id) DO UPDATE SET "
                "status=excluded.status, decided_by=excluded.decided_by, decided_at=excluded.decided_at",
                (
                    req.approval_id,
                    req.task_id,
                    req.agent_id,
                    req.tool_name,
                    req.action,
                    req.target_resource,
                    json.dumps(sanitize_for_log(req.args_summary)),
                    req.reason,
                    req.risk_score,
                    req.diff_preview,
                    1 if req.reversible else 0,
                    1 if req.requires_pin else 0,
                    req.pin_category,
                    req.status,
                    req.decided_by,
                    req.created_at,
                    req.expires_at,
                    req.decided_at,
                ),
            )
            self._db.commit()

    def list_approvals(self, status: Optional[str] = "pending", limit: int = 50) -> list[ApprovalRequest]:
        sql = "SELECT * FROM approval_requests "
        params: list[Any] = []
        if status:
            sql += "WHERE status = ? "
            params.append(status)
        sql += "ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        out: list[ApprovalRequest] = []
        for r in rows:
            keys = r.keys()
            out.append(
                ApprovalRequest(
                    approval_id=r["approval_id"],
                    task_id=r["task_id"] or "",
                    agent_id=r["agent_id"],
                    tool_name=r["tool_name"],
                    action=r["action"],
                    target_resource=r["target_resource"] or "",
                    args_summary=json.loads(r["args_summary_json"] or "{}"),
                    reason=r["reason"],
                    risk_score=r["risk_score"],
                    diff_preview=r["diff_preview"],
                    reversible=bool(r["reversible"]),
                    requires_pin=bool(r["requires_pin"]) if "requires_pin" in keys else False,
                    pin_category=r["pin_category"] if "pin_category" in keys else None,
                    status=r["status"],
                    decided_by=r["decided_by"],
                    created_at=r["created_at"],
                    expires_at=r["expires_at"],
                    decided_at=r["decided_at"],
                )
            )
        return out

    # ------------------------------------------------------------------
    # Security PIN & Operator Settings Helpers
    # ------------------------------------------------------------------

    def get_security_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute(
                "SELECT value_json FROM security_settings WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def set_security_setting(self, key: str, value: Any) -> None:
        with self._lock:
            if value is None:
                self._db.execute("DELETE FROM security_settings WHERE key = ?", (key,))
            else:
                self._db.execute(
                    "INSERT INTO security_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                    (key, json.dumps(value), time.time()),
                )
            self._db.commit()

    def has_security_pin(self) -> bool:
        stored = self.get_security_setting("pin_hash")
        if isinstance(stored, str) and stored.startswith("pbkdf2_sha256$"):
            return True
        env_pin = str(os.environ.get("HERMCLAW_SECURITY_PIN") or "").strip()
        return len(env_pin) >= 4

    def set_security_pin(self, pin: str) -> None:
        from hermclaw.sentinel.pin_auth import hash_pin

        self.set_security_setting("pin_hash", hash_pin(pin))

    def clear_security_pin(self) -> None:
        self.set_security_setting("pin_hash", None)
        self.clear_trusted_channel_owners()

    @staticmethod
    def _is_group_chat_id(external_user_id: str) -> bool:
        uid = str(external_user_id or "").strip().lower()
        return (not uid) or uid.startswith("-") or "@g.us" in uid or "@broadcast" in uid

    def is_trusted_channel_owner(self, channel: str, external_user_id: str) -> bool:
        ch = str(channel or "").strip().lower()
        uid = str(external_user_id or "").strip()
        if not ch or self._is_group_chat_id(uid):
            return False
        owners = self.get_security_setting("trusted_channel_owners", [])
        if not isinstance(owners, list):
            return False
        return f"{ch}:{uid}" in owners

    def add_trusted_channel_owner(self, channel: str, external_user_id: str) -> bool:
        ch = str(channel or "").strip().lower()
        uid = str(external_user_id or "").strip()
        if not ch or self._is_group_chat_id(uid):
            return False
        owners = self.get_security_setting("trusted_channel_owners", [])
        cur = [str(x) for x in owners] if isinstance(owners, list) else []
        entry = f"{ch}:{uid}"
        if entry not in cur:
            cur.append(entry)
            self.set_security_setting("trusted_channel_owners", cur)
        return True

    def remove_trusted_channel_owner(self, channel: str, external_user_id: str) -> None:
        ch = str(channel or "").strip().lower()
        uid = str(external_user_id or "").strip()
        owners = self.get_security_setting("trusted_channel_owners", [])
        if not isinstance(owners, list):
            return
        entry = f"{ch}:{uid}"
        updated = [str(x) for x in owners if str(x) != entry]
        self.set_security_setting("trusted_channel_owners", updated or None)

    def clear_trusted_channel_owners(self) -> None:
        self.set_security_setting("trusted_channel_owners", None)

    def verify_security_pin(self, pin: str) -> bool:
        from hermclaw.sentinel.pin_auth import verify_pin_hash

        candidate = str(pin if pin is not None else "").strip()
        if not candidate:
            return False
        stored = self.get_security_setting("pin_hash")
        if isinstance(stored, str) and stored.startswith("pbkdf2_sha256$"):
            return verify_pin_hash(candidate, stored)
        env_pin = str(os.environ.get("HERMCLAW_SECURITY_PIN") or "").strip()
        if len(env_pin) >= 4:
            return hmac.compare_digest(candidate, env_pin)
        return False

    def is_pin_required_for_critical(self) -> bool:
        val = self.get_security_setting("require_pin_for_critical", True)
        return bool(True if val is None else val)

    def set_pin_required_for_critical(self, enabled: bool) -> None:
        self.set_security_setting("require_pin_for_critical", bool(enabled))

    def is_pin_required_for_owner(self) -> bool:
        """Whether the recognized local/paired owner is also asked for a PIN when no untrusted source is involved."""
        val = self.get_security_setting("require_pin_for_owner", False)
        return bool(False if val is None else val)

    def set_pin_required_for_owner(self, enabled: bool) -> None:
        self.set_security_setting("require_pin_for_owner", bool(enabled))

    # ------------------------------------------------------------------
    # Signed Scheduled Task Authorizations (setup-time PIN -> unattended run)
    # ------------------------------------------------------------------

    @staticmethod
    def hash_schedule_prompt(prompt: str) -> str:
        norm = " ".join(str(prompt or "").strip().split())
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()

    def _schedule_sign_body(
        self,
        *,
        job_key: str,
        prompt_hash: str,
        schedule_spec: str,
        authorized_by: str,
        pin_verified: bool,
    ) -> dict[str, Any]:
        return {
            "job_key": job_key,
            "prompt_hash": prompt_hash,
            "schedule_spec": schedule_spec,
            "authorized_by": authorized_by,
            "pin_verified": bool(pin_verified),
        }

    def grant_schedule_authorization(
        self,
        job_key: str,
        prompt: str,
        *,
        schedule_spec: str = "",
        authorized_by: str = "owner:local",
        pin_verified: bool = True,
    ) -> dict[str, Any]:
        """Record an HMAC-signed pre-authorization for a scheduled automation at setup time."""
        clean_key = str(job_key or "").strip()
        if not clean_key:
            raise ValueError("job_key cannot be empty.")
        prompt_hash = self.hash_schedule_prompt(prompt)
        clean_sched = str(schedule_spec or "").strip()
        clean_actor = str(authorized_by or "owner:local").strip()
        sig = self.sign_payload(
            self._schedule_sign_body(
                job_key=clean_key,
                prompt_hash=prompt_hash,
                schedule_spec=clean_sched,
                authorized_by=clean_actor,
                pin_verified=pin_verified,
            )
        )
        now = time.time()
        with self._lock:
            self._db.execute(
                """
                INSERT INTO scheduled_task_authorizations
                    (job_key, prompt_hash, schedule_spec, authorized_by, pin_verified, signature, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_key) DO UPDATE SET
                    prompt_hash = excluded.prompt_hash,
                    schedule_spec = excluded.schedule_spec,
                    authorized_by = excluded.authorized_by,
                    pin_verified = excluded.pin_verified,
                    signature = excluded.signature,
                    created_at = excluded.created_at
                """,
                (clean_key, prompt_hash, clean_sched, clean_actor, 1 if pin_verified else 0, sig, now),
            )
            self._db.commit()
        return {
            "job_key": clean_key,
            "prompt_hash": prompt_hash,
            "schedule_spec": clean_sched,
            "authorized_by": clean_actor,
            "pin_verified": bool(pin_verified),
        }

    def is_schedule_authorized(
        self,
        job_key: Optional[str] = None,
        prompt: Optional[str] = None,
    ) -> bool:
        """Verify cryptographically that *job_key* (or prompt hash) was pre-authorized at setup."""
        candidates: list[str] = []
        if job_key and str(job_key).strip():
            candidates.append(str(job_key).strip())
        expected_hash = self.hash_schedule_prompt(prompt) if prompt is not None else None
        if expected_hash:
            candidates.append(f"prompt:{expected_hash[:24]}")
        if not candidates:
            return False

        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM scheduled_task_authorizations WHERE job_key IN ({','.join('?' for _ in candidates)})",
                candidates,
            ).fetchall()

        for row in rows:
            if expected_hash is not None and row["prompt_hash"] != expected_hash:
                continue
            valid = self.verify_payload(
                self._schedule_sign_body(
                    job_key=row["job_key"],
                    prompt_hash=row["prompt_hash"],
                    schedule_spec=row["schedule_spec"],
                    authorized_by=row["authorized_by"],
                    pin_verified=bool(row["pin_verified"]),
                ),
                row["signature"],
            )
            if valid:
                return True
        return False

    def revoke_schedule_authorization(self, job_key: str) -> bool:
        clean_key = str(job_key or "").strip()
        if not clean_key:
            return False
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM scheduled_task_authorizations WHERE job_key = ?",
                (clean_key,),
            )
            self._db.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Security Incidents Helpers
    # ------------------------------------------------------------------

    def list_incidents(self, resolved: Optional[bool] = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM security_incidents "
        params: list[Any] = []
        if resolved is not None:
            sql += "WHERE resolved = ? "
            params.append(1 if resolved else 0)
        sql += "ORDER BY timestamp DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                evidence = json.loads(r["evidence_json"] or "{}")
            except Exception:
                evidence = {}
            out.append({
                "incident_id": r["incident_id"],
                "timestamp": r["timestamp"],
                "severity": r["severity"],
                "category": r["category"],
                "agent_id": r["agent_id"],
                "task_id": r["task_id"],
                "tool_name": r["tool_name"],
                "risk_score": r["risk_score"],
                "description": r["description"],
                "evidence": evidence,
                "containment_action": r["containment_action"],
                "resolved": bool(r["resolved"]),
                "resolved_by": r["resolved_by"],
                "resolved_at": r["resolved_at"],
            })
        return out

    def resolve_incident(self, incident_id: str, resolved_by: str = "operator") -> bool:
        with self._lock:
            cur = self._db.execute(
                "UPDATE security_incidents SET resolved = 1, resolved_by = ?, resolved_at = ? WHERE incident_id = ?",
                (resolved_by, time.time(), incident_id),
            )
            self._db.commit()
            return cur.rowcount > 0
