"""Reversible Action Engine: pre-execution backups, diff previews, and verified rollback."""

from __future__ import annotations

import difflib
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import structlog

from hermclaw.config import hermclaw_home
from hermclaw.sentinel.models import GatewayDecision, compute_integrity_hash, get_current_context
from hermclaw.sentinel.store import SentinelStore, sanitize_for_log

logger = structlog.get_logger(__name__)

# Actions for which a verified pre-image backup & rollback can be established
REVERSIBLE_FILE_TOOLS = frozenset({"file_write", "file_edit", "patch"})
NON_REVERSIBLE_TOOLS = frozenset({
    "shell", "code_exec", "process", "browser", "browser_vision",
    "app_launcher", "computer", "home_assistant", "openhue", "sonos",
})


class ReversibleActionEngine:
    """Establishes pre-execution snapshots and provides verified rollback."""

    def __init__(self, store: SentinelStore, snapshot_dir: Optional[Path] = None) -> None:
        self._store = store
        self.snapshot_dir = Path(snapshot_dir) if snapshot_dir else (hermclaw_home() / "sentinel_snapshots")
        self.snapshot_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    @staticmethod
    def is_action_reversible(tool_name: str, args: dict[str, Any]) -> bool:
        """Strictly truthful reversibility indicator (never false-claims reversibility)."""
        if tool_name in REVERSIBLE_FILE_TOOLS:
            return bool(args.get("path") or args.get("file_path") or args.get("target_file"))
        if tool_name == "memory" and str(args.get("action") or "").lower() in ("store", "delete"):
            return True
        return False

    @staticmethod
    def _resolve_target(args: dict[str, Any], workspace_scope: Optional[str]) -> Optional[Path]:
        raw = args.get("path") or args.get("file_path") or args.get("target_file")
        if not raw:
            return None
        cand = Path(os.path.expanduser(str(raw)))
        if workspace_scope and not cand.is_absolute():
            return (Path(os.path.expanduser(workspace_scope)) / cand).resolve()
        return cand.resolve()

    @staticmethod
    def preview_file_change(tool_name: str, args: dict[str, Any], *, workspace_scope: Optional[str] = None) -> str:
        """Produce a bounded unified diff preview before executing a file modification."""
        target = ReversibleActionEngine._resolve_target(args, workspace_scope)
        if target is None:
            return ""
        old_text = ""
        if target.exists() and target.is_file():
            try:
                old_text = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return f"[Binary or unreadable file: {target}]"

        if tool_name == "file_write":
            new_text = str(args.get("content") or "")
        elif tool_name == "file_edit":
            old_sub = str(args.get("old_string") or args.get("target") or "")
            new_sub = str(args.get("new_string") or args.get("replacement") or "")
            new_text = old_text.replace(old_sub, new_sub, 1) if old_sub else old_text
        else:
            new_text = str(args.get("patch") or args.get("diff") or "")

        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{target.name}",
                tofile=f"b/{target.name}",
                n=2,
            )
        )
        return "".join(diff_lines)[:3000]

    def create_pre_snapshot(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        decision: Optional[GatewayDecision] = None,
    ) -> Optional[str]:
        """Backup existing target file (or mark new creation) before mutating."""
        if tool_name not in REVERSIBLE_FILE_TOOLS:
            return None
        ctx = get_current_context()
        ws = ctx.workspace_scope if ctx else None
        target = self._resolve_target(args, ws)
        if target is None:
            return None

        snap_id = f"snap_{uuid.uuid4().hex[:12]}"
        existed = target.exists() and target.is_file()
        backup_path: Optional[Path] = None
        pre_hash: Optional[str] = None
        if existed:
            raw_bytes = target.read_bytes()
            pre_hash = compute_integrity_hash(raw_bytes)
            backup_path = self.snapshot_dir / f"{snap_id}_{target.name}.bak"
            shutil.copy2(target, backup_path)
            try:
                os.chmod(backup_path, 0o600)
            except OSError:
                pass

        preview = self.preview_file_change(tool_name, args, workspace_scope=ws)
        with self._store._lock:
            self._store._db.execute(
                "INSERT INTO recovery_snapshots ("
                "snapshot_id, task_id, agent_id, tool_name, action_type, target_path, "
                "backup_path, pre_hash, reversible, status, preview_diff, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'staged', ?, ?)",
                (
                    snap_id,
                    ctx.task_id if ctx else None,
                    ctx.agent_id if ctx else "primary",
                    tool_name,
                    tool_name,
                    str(target),
                    str(backup_path) if backup_path else None,
                    pre_hash,
                    preview,
                    time.time(),
                ),
            )
            self._store._db.commit()
        return snap_id

    def record_config_or_file_snapshot(self, target_path: Path, action_type: str = "config_save") -> Optional[str]:
        """Capture snapshot for config or protected identity file backups."""
        target = Path(target_path).resolve()
        if not target.exists() or not target.is_file():
            return None
        snap_id = f"snap_{uuid.uuid4().hex[:12]}"
        raw = target.read_bytes()
        pre_hash = compute_integrity_hash(raw)
        backup = self.snapshot_dir / f"{snap_id}_{target.name}.bak"
        shutil.copy2(target, backup)
        with self._store._lock:
            self._store._db.execute(
                "INSERT INTO recovery_snapshots ("
                "snapshot_id, task_id, agent_id, tool_name, action_type, target_path, "
                "backup_path, pre_hash, reversible, status, created_at"
                ") VALUES (?, 'system', 'system', 'system', ?, ?, ?, ?, 1, 'committed', ?)",
                (snap_id, action_type, str(target), str(backup), pre_hash, time.time()),
            )
            self._store._db.commit()
        return snap_id

    def finalize_snapshot(self, snapshot_id: str, *, ok: bool) -> None:
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT target_path FROM recovery_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
            if row is None:
                return
            target = Path(row["target_path"])
            post_hash = compute_integrity_hash(target.read_bytes()) if (ok and target.exists() and target.is_file()) else None
            new_status = "committed" if ok else "failed"
            self._store._db.execute(
                "UPDATE recovery_snapshots SET status = ?, post_hash = ? WHERE snapshot_id = ?",
                (new_status, post_hash, snapshot_id),
            )
            self._store._db.commit()

    def list_snapshots(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._store._lock:
            rows = self._store._db.execute(
                "SELECT * FROM recovery_snapshots ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _read_preview_text(path: Optional[Path], max_chars: int = 4000) -> tuple[str, bool, bool]:
        if path is None or not path.exists() or not path.is_file():
            return "", False, False
        raw = path.read_bytes()
        if b"\x00" in raw[:4096]:
            return f"[Binary file ({len(raw)} bytes)]", True, False
        text = raw.decode("utf-8", errors="replace")
        truncated = len(text) > max_chars
        return str(sanitize_for_log(text[:max_chars])), False, truncated

    def get_snapshot_diff(self, snapshot_id: str, *, max_chars: int = 4000) -> dict[str, Any]:
        """Return before/after text and unified diff for a recovery snapshot before restoring."""
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT * FROM recovery_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return {"ok": False, "error": f"Snapshot '{snapshot_id}' not found."}

        target = Path(row["target_path"])
        backup = Path(row["backup_path"]) if row["backup_path"] else None
        before_text, before_bin, before_trunc = self._read_preview_text(backup, max_chars=max_chars)
        after_text, after_bin, after_trunc = self._read_preview_text(target, max_chars=max_chars)

        if before_bin or after_bin:
            diff_text = "Binary file change cannot be shown line-by-line."
        else:
            diff_lines = list(
                difflib.unified_diff(
                    before_text.splitlines(),
                    after_text.splitlines(),
                    fromfile=f"backup/{target.name}",
                    tofile=f"current/{target.name}",
                    lineterm="",
                )
            )
            diff_text = "\n".join(diff_lines)
            if not diff_text and row["preview_diff"]:
                diff_text = str(sanitize_for_log(str(row["preview_diff"])))
        return {
            "ok": True,
            "kind": "snapshot",
            "snapshot_id": snapshot_id,
            "tool_name": row["tool_name"],
            "status": row["status"],
            "target_path": str(target),
            "before_label": "Saved Backup (Before Change)" if backup else "(File did not exist before)",
            "after_label": "Current File on Disk" if target.exists() else "(File currently missing / deleted)",
            "before": before_text,
            "after": after_text,
            "unified_diff": diff_text[:max_chars],
            "truncated": before_trunc or after_trunc or len(diff_text) > max_chars,
        }

    def rollback_snapshot(self, snapshot_id: str, *, triggered_by: str = "operator") -> dict[str, Any]:
        """Restore *snapshot_id* to its exact pre-execution state and verify SHA-256 hash."""
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT * FROM recovery_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return {"ok": False, "error": f"Snapshot '{snapshot_id}' not found."}
        if not row["reversible"]:
            return {"ok": False, "error": f"Snapshot '{snapshot_id}' is marked non-reversible."}

        target = Path(row["target_path"])
        backup_str = row["backup_path"]
        pre_hash = row["pre_hash"]

        if backup_str:
            backup = Path(backup_str)
            if not backup.exists():
                return {"ok": False, "error": f"Backup file missing at {backup}"}
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, target)
            restored_hash = compute_integrity_hash(target.read_bytes())
            verified = (restored_hash == pre_hash)
        else:
            # File did not exist prior to action -> remove newly created file
            if target.exists():
                target.unlink()
            verified = not target.exists()

        if not verified:
            return {"ok": False, "error": "Post-rollback integrity verification failed.", "hash_verified": False}

        with self._store._lock:
            self._store._db.execute(
                "UPDATE recovery_snapshots SET status = 'rolled_back', rolled_back_at = ? WHERE snapshot_id = ?",
                (time.time(), snapshot_id),
            )
            self._store._db.commit()

        self._store.append_audit_event(
            profile="default",
            agent_id="system",
            principal_id=triggered_by,
            requested_action="rollback",
            target_resource=str(target),
            authorization_result="allow",
            risk_score=10,
            risk_level="low",
            policy_applied="reversible_action_rollback",
            execution_outcome="rolled_back",
            details={"snapshot_id": snapshot_id, "hash_verified": True},
        )
        return {"ok": True, "snapshot_id": snapshot_id, "restored_path": str(target), "hash_verified": True}
