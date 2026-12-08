"""Memory Protection Firewall: provenance, tier separation, injection filtering, and versioning."""

from __future__ import annotations

import json
import sqlite3
import difflib
import time
import uuid
from pathlib import Path
from typing import Any, Optional, Sequence

import structlog

from hermclaw.sentinel.models import (
    ExecutionContext,
    TRUST_RANK,
    TrustDNA,
    TrustLevel,
    compute_integrity_hash,
    get_current_context,
)
from hermclaw.sentinel.store import SentinelStore, sanitize_for_log
from hermclaw.sentinel.trust_dna import TrustDNAEngine

logger = structlog.get_logger(__name__)

# Tier A stores define trusted instructions / user identity; untrusted origins cannot modify them.
TIER_A_STORES = frozenset({"soul_md", "user_md", "user_preference", "user_info", "user_policy"})


class MemoryWriteDenied(PermissionError):
    """Raised when SENTINEL Memory Firewall rejects an unauthorized or poisoned memory write."""


class MemoryGuard:
    """Enforces provenance, trust separation, versioning, and rollback across agent memory."""

    def __init__(
        self,
        store: SentinelStore,
        *,
        trust_dna: Optional[TrustDNAEngine] = None,
        emergency_controller: Optional[Any] = None,
    ) -> None:
        self._store = store
        self.trust_dna = trust_dna or TrustDNAEngine()
        self.emergency_controller = emergency_controller

    def _active_context(self) -> ExecutionContext:
        ctx = get_current_context()
        if ctx is not None:
            return ctx
        return ExecutionContext(
            principal_id="owner:local",
            agent_id="primary",
            profile="default",
            channel="direct",
            source_trust=TrustLevel.USER_AUTHORIZED,
        )

    def authorize_write(
        self,
        *,
        store_name: str,
        content: str,
        category: str = "general",
        origin: Optional[str] = None,
        context: Optional[ExecutionContext] = None,
        is_user_direct: bool = False,
    ) -> tuple[bool, TrustDNA, str, str]:
        """Validate a memory write request.

        Returns `(allowed, dna, sanitized_content, reason)`.
        """
        ctx = context or self._active_context()

        # 1. Respect Emergency Memory Freeze
        if self.emergency_controller is not None and self.emergency_controller.is_memory_frozen:
            self._log_memory_event(ctx, store_name, "deny", "Memory writes frozen by SENTINEL Emergency Controller.")
            return False, self.trust_dna.mint(
                source_type="memory_entry",
                origin=origin or ctx.channel,
                trust_classification=TrustLevel.SUSPICIOUS_CONTENT,
                content=content,
            ), "", "Memory writes are frozen under Emergency Containment."

        is_tier_a = store_name in TIER_A_STORES or category in (
            "user_preference",
            "user_preferences",
            "preference",
            "preferences",
            "user_info",
            "user_policy",
            "policy",
            "security_policy",
        )

        # 2. Subagents and untrusted channels/web/tools may NEVER rewrite Tier-A user preferences / SOUL.md
        if is_tier_a and not is_user_direct:
            if ctx.parent_agent_id is not None or ctx.channel == "delegate":
                msg = f"Subagent '{ctx.agent_id}' cannot modify trusted user preferences/identity ({store_name})."
                self._log_memory_event(ctx, store_name, "deny", msg)
                return False, self.trust_dna.mint(
                    source_type="subagent_message",
                    origin=ctx.agent_id,
                    trust_classification=TrustLevel.UNKNOWN_AGENT_CONTENT,
                    content=content,
                ), "", msg

            if TRUST_RANK.get(ctx.source_trust, 0) < TRUST_RANK[TrustLevel.USER_AUTHORIZED]:
                msg = f"Untrusted origin '{ctx.source_trust.value}' ({ctx.channel}) cannot modify trusted {store_name}."
                self._log_memory_event(ctx, store_name, "deny", msg)
                return False, self.trust_dna.mint(
                    source_type="memory_entry",
                    origin=origin or ctx.channel,
                    trust_classification=ctx.source_trust,
                    content=content,
                ), "", msg

        # 3. Scan content for indirect prompt injection
        flags = self.trust_dna.scan_content(content, source_type="memory_entry")
        if flags:
            if is_tier_a or TRUST_RANK.get(ctx.source_trust, 0) < TRUST_RANK[TrustLevel.USER_AUTHORIZED]:
                msg = f"Blocked prompt-injection pattern {flags} from entering trusted {store_name}."
                self._log_memory_event(ctx, store_name, "deny", msg, taint_flags=flags)
                return False, self.trust_dna.mint(
                    source_type="memory_entry",
                    origin=origin or ctx.channel,
                    trust_classification=TrustLevel.SUSPICIOUS_CONTENT,
                    content=content,
                    taint_flags=flags,
                ), "", msg

        # 4. Scrub any secret literals out before persisting long-term memories
        clean_content = sanitize_for_log(content)
        if not isinstance(clean_content, str):
            clean_content = str(clean_content)

        trust = (
            TrustLevel.USER_AUTHORIZED
            if (is_tier_a or is_user_direct) and TRUST_RANK.get(ctx.source_trust, 0) >= TRUST_RANK[TrustLevel.USER_AUTHORIZED]
            else TrustLevel.SUSPICIOUS_CONTENT if flags
            else TrustLevel.UNKNOWN_AGENT_CONTENT if ctx.parent_agent_id
            else TrustLevel.UNTRUSTED_EXTERNAL_CONTENT
        )

        dna = self.trust_dna.mint(
            source_type="memory_entry",
            origin=origin or f"{ctx.channel}:{ctx.agent_id}",
            trust_classification=trust,
            content=clean_content,
            taint_flags=flags,
            history_entry=f"memory_write:{store_name}",
            scan_text=False,
        )
        return True, dna, clean_content, ("Quarantined suspicious memory" if flags else "Allowed")

    def record_version(
        self,
        *,
        record_id: str,
        store_name: str,
        profile: str,
        previous_content: Optional[str],
        new_content: str,
        dna: TrustDNA,
        changed_by: Optional[str] = None,
        quarantined: Optional[bool] = None,
    ) -> int:
        """Persist provenance and an immutable revision record in sentinel.db."""
        is_q = (
            quarantined
            if quarantined is not None
            else (dna.trust_classification == TrustLevel.SUSPICIOUS_CONTENT or bool(dna.taint_flags))
        )
        new_hash = compute_integrity_hash(new_content) or ""
        prev_hash = compute_integrity_hash(previous_content) if previous_content is not None else None
        actor = changed_by or dna.origin
        now = time.time()

        with self._store._lock:
            existing = self._store._db.execute(
                "SELECT version FROM memory_provenance WHERE record_id = ?",
                (record_id,),
            ).fetchone()
            next_ver = (int(existing["version"]) + 1) if existing else 1

            self._store._db.execute(
                "INSERT INTO memory_provenance ("
                "record_id, store_name, profile, trust_classification, source_id, "
                "source_type, origin, parent_refs_json, content_hash, version, "
                "taint_flags_json, quarantined, approved_by, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(record_id) DO UPDATE SET "
                "trust_classification=excluded.trust_classification, content_hash=excluded.content_hash, "
                "version=excluded.version, taint_flags_json=excluded.taint_flags_json, "
                "quarantined=excluded.quarantined, origin=excluded.origin",
                (
                    record_id,
                    store_name,
                    profile,
                    dna.trust_classification.value,
                    dna.source_id,
                    dna.source_type,
                    dna.origin,
                    json.dumps(dna.parent_refs),
                    new_hash,
                    next_ver,
                    json.dumps(dna.taint_flags),
                    1 if is_q else 0,
                    actor if dna.trust_classification == TrustLevel.USER_AUTHORIZED else None,
                    now,
                ),
            )
            cur = self._store._db.execute(
                "INSERT INTO memory_revisions ("
                "record_id, store_name, profile, version, previous_content, new_content, "
                "previous_hash, new_hash, provenance_json, changed_by, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record_id,
                    store_name,
                    profile,
                    next_ver,
                    previous_content,
                    new_content,
                    prev_hash,
                    new_hash,
                    json.dumps(dna.model_dump()),
                    actor,
                    now,
                ),
            )
            rev_id = int(cur.lastrowid or 0)
            self._store._db.commit()

        self._store.append_audit_event(
            profile=profile,
            agent_id=actor,
            principal_id=actor,
            requested_action="memory_write",
            target_resource=f"{store_name}:{record_id}",
            authorization_result="allow" if not is_q else "require_approval",
            risk_score=70 if is_q else 10,
            risk_level="high" if is_q else "normal",
            trust_classification=dna.trust_classification.value,
            trust_provenance=dna.model_dump(),
            policy_applied="memory_guard",
            execution_outcome="success",
            details={"version": next_ver, "quarantined": is_q, "revision_id": rev_id},
        )
        return rev_id

    def set_quarantine(self, record_id: str, quarantined: bool, *, operator: str = "operator") -> bool:
        with self._store._lock:
            cur = self._store._db.execute(
                "UPDATE memory_provenance SET quarantined = ?, approved_by = ? WHERE record_id = ?",
                (1 if quarantined else 0, None if quarantined else operator, record_id),
            )
            self._store._db.commit()
            return cur.rowcount > 0

    def is_quarantined(self, record_id: str) -> bool:
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT quarantined, trust_classification FROM memory_provenance WHERE record_id = ?",
                (record_id,),
            ).fetchone()
        if row is None:
            return False
        return bool(row["quarantined"]) or row["trust_classification"] == TrustLevel.SUSPICIOUS_CONTENT.value

    def filter_retrieved_memories(self, items: Sequence[dict[str, Any]], *, text_key: str = "content") -> list[dict[str, Any]]:
        """Drop quarantined or prompt-injection-tainted memories before prompt injection."""
        safe: list[dict[str, Any]] = []
        for item in items:
            rid = str(item.get("id") or "")
            txt = str(item.get(text_key) or "")
            if rid and self.is_quarantined(rid):
                continue
            if self.trust_dna.scan_content(txt, source_type="memory_entry"):
                if rid:
                    self.set_quarantine(rid, True, operator="sentinel_auto_filter")
                continue
            safe.append(dict(item))
        return safe

    def get_history(
        self,
        *,
        store_name: Optional[str] = None,
        profile: Optional[str] = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        conds: list[str] = []
        params: list[Any] = []
        if store_name:
            conds.append("store_name = ?")
            params.append(store_name)
        if profile:
            conds.append("profile = ?")
            params.append(profile)
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        lim = max(1, min(int(limit), 500))
        with self._store._lock:
            prov_rows = self._store._db.execute(
                f"SELECT * FROM memory_provenance {where} ORDER BY created_at DESC LIMIT ?",
                [*params, lim],
            ).fetchall()
            rev_rows = self._store._db.execute(
                f"SELECT * FROM memory_revisions {where} ORDER BY revision_id DESC LIMIT ?",
                [*params, lim],
            ).fetchall()
        return {
            "provenance": [dict(r) for r in prov_rows],
            "revisions": [dict(r) for r in rev_rows],
        }

    def get_revision_diff(self, revision_id: int, *, max_chars: int = 4000) -> dict[str, Any]:
        """Return before/after text and unified diff for a memory revision before rolling back."""
        with self._store._lock:
            rev = self._store._db.execute(
                "SELECT * FROM memory_revisions WHERE revision_id = ?",
                (revision_id,),
            ).fetchone()
        if rev is None:
            return {"ok": False, "error": f"Revision {revision_id} not found."}

        before_full = str(sanitize_for_log(str(rev["previous_content"] or "")))
        after_full = str(sanitize_for_log(str(rev["new_content"] or "")))
        before = before_full[:max_chars]
        after = after_full[:max_chars]
        diff_lines = list(
            difflib.unified_diff(
                before.splitlines(),
                after.splitlines(),
                fromfile=f"rev_{revision_id}_before",
                tofile=f"rev_{revision_id}_after",
                lineterm="",
            )
        )
        diff_text = "\n".join(diff_lines)
        return {
            "ok": True,
            "kind": "memory_revision",
            "revision_id": int(revision_id),
            "store_name": rev["store_name"],
            "record_id": rev["record_id"],
            "changed_by": rev["changed_by"],
            "before_label": "Previous Version (Will Restore To This)",
            "after_label": "Modified Version",
            "before": before,
            "after": after,
            "unified_diff": diff_text[:max_chars],
            "truncated": len(before_full) > max_chars or len(after_full) > max_chars or len(diff_text) > max_chars,
        }

    def rollback_revision(
        self,
        revision_id: int,
        *,
        identity_paths_map: Optional[dict[str, Path]] = None,
        vector_memory: Optional[Any] = None,
        operator: str = "operator",
    ) -> dict[str, Any]:
        """Roll back a versioned memory entry or identity file to its previous content."""
        with self._store._lock:
            rev = self._store._db.execute(
                "SELECT * FROM memory_revisions WHERE revision_id = ?",
                (revision_id,),
            ).fetchone()
        if rev is None:
            return {"ok": False, "error": f"Revision {revision_id} not found."}

        store_name = rev["store_name"]
        prev_content = rev["previous_content"]
        rec_id = rev["record_id"]

        if store_name in ("user_md", "memory_md", "soul_md"):
            if identity_paths_map and store_name in identity_paths_map:
                target_path = identity_paths_map[store_name]
                if prev_content is None:
                    return {"ok": False, "error": "No prior snapshot content stored for this revision."}
                target_path.write_text(prev_content, encoding="utf-8")
                dna = self.trust_dna.mint(
                    source_type="system_policy",
                    origin=operator,
                    trust_classification=TrustLevel.USER_AUTHORIZED,
                    content=prev_content,
                )
                self.record_version(
                    record_id=rec_id,
                    store_name=store_name,
                    profile=rev["profile"],
                    previous_content=rev["new_content"],
                    new_content=prev_content,
                    dna=dna,
                    changed_by=operator,
                    quarantined=False,
                )
                return {"ok": True, "restored_store": store_name, "version": rev["version"]}

        if store_name == "vector_memory" and vector_memory is not None:
            if prev_content is None:
                vector_memory._db.execute("DELETE FROM memory_vectors WHERE id = ?", (rec_id,))
            else:
                vector_memory._db.execute(
                    "UPDATE memory_vectors SET content = ? WHERE id = ?",
                    (prev_content, rec_id),
                )
            vector_memory._db.commit()
            return {"ok": True, "restored_store": "vector_memory", "record_id": rec_id}

        return {"ok": False, "error": f"Cannot roll back store '{store_name}' in current runtime context."}

    def verify_integrity(self, content: str, record_id: str) -> bool:
        """Check whether stored content matches SENTINEL's SHA-256 provenance digest."""
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT content_hash FROM memory_provenance WHERE record_id = ?",
                (record_id,),
            ).fetchone()
        if row is None:
            return False
        return (compute_integrity_hash(content) or "") == row["content_hash"]

    def _log_memory_event(
        self,
        ctx: ExecutionContext,
        store_name: str,
        outcome: str,
        reason: str,
        *,
        taint_flags: Optional[Sequence[str]] = None,
    ) -> None:
        self._store.append_audit_event(
            profile=ctx.profile,
            agent_id=ctx.agent_id,
            principal_id=ctx.principal_id,
            task_id=ctx.task_id,
            session_id=ctx.session_id,
            tool_name="memory_guard",
            requested_action="memory_write",
            target_resource=store_name,
            authorization_result=outcome,
            risk_score=75 if outcome == "deny" else 15,
            risk_level="high" if outcome == "deny" else "low",
            trust_classification=ctx.source_trust.value,
            policy_applied="memory_firewall",
            execution_outcome="blocked" if outcome == "deny" else "success",
            details={"reason": reason, "taint_flags": list(taint_flags or [])},
        )
