"""SQLite-backed persistent memory, one database file per profile.

Ported from Hermes Agent's ~/.hermes/state.db: same schema shape, same
WAL-mode rationale (a concurrent reader like `hermclaw status` never
blocks an in-progress agent turn's writes), same FTS5-backed
session_search episodic-recall tool. Uses the stdlib `sqlite3` module,
per the build spec, wrapped with a lock plus asyncio.to_thread helpers so
it's safe to call from the async agent loop without blocking the event
loop or racing concurrent callers.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _sanitize_fts_query(query: str) -> str:
    """Turn free-text user input into a safe FTS5 MATCH expression: each
    word becomes a quoted phrase token, OR'd together, so punctuation in
    the input can never be interpreted as FTS5 query syntax."""
    tokens = re.findall(r"\w+", query)
    if not tokens:
        return '""'
    return " OR ".join(f'"{t}"' for t in tokens)


@dataclasses.dataclass
class MessageHit:
    message_id: int
    session_id: str
    role: str
    content: str
    created_at: str
    rank: float = 0.0


@dataclasses.dataclass
class SessionRow:
    id: str
    channel: Optional[str]
    model: Optional[str]
    started_at: Optional[str]
    ended_at: Optional[str]
    token_count: int
    cost_usd: float
    title: Optional[str]
    parent_session_id: Optional[str]


@dataclasses.dataclass
class MessageRow:
    id: int
    session_id: str
    role: str
    content: str
    tool_calls: Optional[list[dict[str, Any]]]
    reasoning_tokens: int
    created_at: str
    compressed_away: bool


def _row_to_session(row: sqlite3.Row) -> SessionRow:
    return SessionRow(
        id=row["id"], channel=row["channel"], model=row["model"],
        started_at=row["started_at"], ended_at=row["ended_at"],
        token_count=row["token_count"], cost_usd=row["cost_usd"],
        title=row["title"], parent_session_id=row["parent_session_id"],
    )


def _row_to_message(row: sqlite3.Row) -> MessageRow:
    raw_tc = row["tool_calls"]
    return MessageRow(
        id=row["id"], session_id=row["session_id"], role=row["role"], content=row["content"],
        tool_calls=json.loads(raw_tc) if raw_tc else None,
        reasoning_tokens=row["reasoning_tokens"], created_at=row["created_at"],
        compressed_away=bool(row["compressed_away"]),
    )


class MemoryStore:
    """One instance per (profile). Never holds state for more than one
    profile -- callers are responsible for constructing one MemoryStore
    per profile directory (see brain/profiles.py), which is what makes
    profile isolation testable rather than merely documented."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            self._conn.commit()
        # sqlite3 creates new files at the process umask (typically 0o644)
        # -- this holds full conversation history, so tighten it to
        # owner-only regardless of umask. WAL mode also creates -wal/-shm
        # sidecar files that inherit the same exposure; lock those down
        # too whenever they exist.
        for suffix in ("", "-wal", "-shm"):
            sidecar = Path(str(self.db_path) + suffix)
            if sidecar.exists():
                try:
                    sidecar.chmod(0o600)
                except OSError:
                    pass

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    def create_session(
        self,
        session_id: Optional[str] = None,
        channel: Optional[str] = None,
        model: Optional[str] = None,
        title: Optional[str] = None,
        parent_session_id: Optional[str] = None,
    ) -> str:
        sid = session_id or str(uuid.uuid4())
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions (id, channel, model, started_at, title, parent_session_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, channel, model, _now_iso(), title, parent_session_id),
            )
            self._conn.commit()
        return sid

    def end_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (_now_iso(), session_id))
            self._conn.commit()

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self._conn.commit()
            return True

    def update_session_usage(self, session_id: str, token_delta: int = 0, cost_usd_delta: float = 0.0) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET token_count = token_count + ?, cost_usd = cost_usd + ? WHERE id = ?",
                (token_delta, cost_usd_delta, session_id),
            )
            self._conn.commit()

    def get_session(self, session_id: str) -> Optional[SessionRow]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return _row_to_session(row) if row else None

    def get_recent_sessions(self, n: int = 20) -> list[SessionRow]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?", (n,)
            ).fetchall()
        return [_row_to_session(r) for r in rows]

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        tool_calls: Optional[list[dict[str, Any]]] = None,
        reasoning_tokens: int = 0,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO messages (session_id, role, content, tool_calls, reasoning_tokens) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, role, content, json.dumps(tool_calls) if tool_calls is not None else None,
                 reasoning_tokens),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def mark_messages_compressed_away(self, message_ids: list[int]) -> None:
        if not message_ids:
            return
        with self._lock:
            self._conn.executemany(
                "UPDATE messages SET compressed_away = 1 WHERE id = ?", [(mid,) for mid in message_ids]
            )
            self._conn.commit()

    def get_session_messages(self, session_id: str, include_compressed_away: bool = True) -> list[MessageRow]:
        query = "SELECT * FROM messages WHERE session_id = ?"
        params: list[Any] = [session_id]
        if not include_compressed_away:
            query += " AND compressed_away = 0"
        query += " ORDER BY id ASC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [_row_to_message(r) for r in rows]

    def session_search(self, query: str, limit: int = 10) -> list[MessageHit]:
        """Hermes Agent's own episodic-recall mechanism, ported
        field-for-field: FTS5 full-text search, not a LIKE scan, so it
        stays fast as the messages table grows (see the perf acceptance
        test in tests/brain/test_memory_store.py)."""
        sql = (
            "SELECT m.id AS id, m.session_id AS session_id, m.role AS role, "
            "m.content AS content, m.created_at AS created_at, bm25(messages_fts) AS rank "
            "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
            "WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?"
        )
        fts_query = _sanitize_fts_query(query)
        with self._lock:
            rows = self._conn.execute(sql, (fts_query, limit)).fetchall()
        return [
            MessageHit(
                message_id=r["id"], session_id=r["session_id"], role=r["role"],
                content=r["content"], created_at=r["created_at"], rank=r["rank"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Turn Telemetry & Cost Analytics
    # ------------------------------------------------------------------

    def record_turn_telemetry(
        self,
        *,
        session_id: str,
        model: str,
        provider: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
        tool_calls_count: int = 0,
        tool_cache_hits: int = 0,
        stop_reason: str = "end_turn",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO turn_telemetry (
                    session_id, model, provider, input_tokens, output_tokens,
                    cache_read_tokens, cost_usd, latency_ms, tool_calls_count,
                    tool_cache_hits, stop_reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    model,
                    provider,
                    int(input_tokens),
                    int(output_tokens),
                    int(cache_read_tokens),
                    float(cost_usd),
                    float(latency_ms),
                    int(tool_calls_count),
                    int(tool_cache_hits),
                    stop_reason,
                    _now_iso(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_telemetry_summary(self, days: int = 30) -> dict[str, Any]:
        days_clamped = max(1, min(int(days), 365))
        cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_clamped)).isoformat()

        with self._lock:
            totals_row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_turns,
                    COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
                    COALESCE(SUM(cache_read_tokens), 0) AS total_cache_read_tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd,
                    COALESCE(AVG(latency_ms), 0.0) AS avg_latency_ms,
                    COALESCE(SUM(tool_calls_count), 0) AS total_tool_calls,
                    COALESCE(SUM(tool_cache_hits), 0) AS total_tool_cache_hits
                FROM turn_telemetry
                WHERE created_at >= ?
                """,
                (cutoff,),
            ).fetchone()

            sess_count = int(self._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])

            by_model_rows = self._conn.execute(
                """
                SELECT
                    COALESCE(model, 'unknown') AS model,
                    COALESCE(provider, 'unknown') AS provider,
                    COUNT(*) AS turns,
                    COALESCE(SUM(input_tokens + output_tokens), 0) AS tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                    COALESCE(AVG(latency_ms), 0.0) AS avg_latency_ms
                FROM turn_telemetry
                WHERE created_at >= ?
                GROUP BY model, provider
                ORDER BY cost_usd DESC, tokens DESC
                """,
                (cutoff,),
            ).fetchall()

            daily_rows = self._conn.execute(
                """
                SELECT
                    SUBSTR(created_at, 1, 10) AS day,
                    COUNT(*) AS turns,
                    COALESCE(SUM(input_tokens + output_tokens), 0) AS tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM turn_telemetry
                WHERE created_at >= ?
                GROUP BY SUBSTR(created_at, 1, 10)
                ORDER BY day DESC
                """,
                (cutoff,),
            ).fetchall()

            recent_rows = self._conn.execute(
                """
                SELECT session_id, model, provider, input_tokens, output_tokens,
                       cost_usd, latency_ms, tool_calls_count, tool_cache_hits,
                       stop_reason, created_at
                FROM turn_telemetry
                ORDER BY id DESC
                LIMIT 15
                """
            ).fetchall()

        total_in = int(totals_row["total_input_tokens"])
        total_out = int(totals_row["total_output_tokens"])
        total_tool_calls = int(totals_row["total_tool_calls"])
        total_cache_hits = int(totals_row["total_tool_cache_hits"])
        hit_rate = round((total_cache_hits / total_tool_calls) * 100.0, 1) if total_tool_calls > 0 else 0.0

        return {
            "days": days_clamped,
            "total_turns": int(totals_row["total_turns"]),
            "total_sessions": sess_count,
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_tokens": total_in + total_out,
            "total_cache_read_tokens": int(totals_row["total_cache_read_tokens"]),
            "total_cost_usd": round(float(totals_row["total_cost_usd"]), 6),
            "avg_latency_ms": round(float(totals_row["avg_latency_ms"]), 1),
            "total_tool_calls": total_tool_calls,
            "total_tool_cache_hits": total_cache_hits,
            "tool_cache_hit_rate": hit_rate,
            "by_model": [
                {
                    "model": r["model"],
                    "provider": r["provider"],
                    "turns": int(r["turns"]),
                    "tokens": int(r["tokens"]),
                    "cost_usd": round(float(r["cost_usd"]), 6),
                    "avg_latency_ms": round(float(r["avg_latency_ms"]), 1),
                }
                for r in by_model_rows
            ],
            "daily": [
                {
                    "date": r["day"],
                    "turns": int(r["turns"]),
                    "tokens": int(r["tokens"]),
                    "cost_usd": round(float(r["cost_usd"]), 6),
                }
                for r in daily_rows
            ],
            "recent_turns": [dict(r) for r in recent_rows],
        }

    def get_spend_snapshot(self) -> dict[str, Any]:
        """Return today's, this month's, and recent paid-turn spend metrics (UTC)."""
        now = datetime.datetime.now(datetime.timezone.utc)
        today_start = now.strftime("%Y-%m-%d")
        month_start = now.strftime("%Y-%m-01")

        with self._lock:
            today_row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS turns,
                    COALESCE(SUM(input_tokens + output_tokens), 0) AS tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM turn_telemetry
                WHERE created_at >= ?
                """,
                (today_start,),
            ).fetchone()

            month_row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS turns,
                    COALESCE(SUM(input_tokens + output_tokens), 0) AS tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM turn_telemetry
                WHERE created_at >= ?
                """,
                (month_start,),
            ).fetchone()

            paid_rows = self._conn.execute(
                """
                SELECT cost_usd
                FROM turn_telemetry
                WHERE cost_usd > 0
                ORDER BY id DESC
                LIMIT 21
                """
            ).fetchall()

            last_row = self._conn.execute(
                """
                SELECT model, provider, cost_usd, (input_tokens + output_tokens) AS tokens, created_at
                FROM turn_telemetry
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()

        paid_costs = [float(r["cost_usd"]) for r in paid_rows]
        prior_paid = paid_costs[1:] if len(paid_costs) > 1 else []
        avg_paid = round(sum(paid_costs) / len(paid_costs), 6) if paid_costs else 0.0
        prev_paid_avg = round(sum(prior_paid) / len(prior_paid), 6) if prior_paid else 0.0
        return {
            "today_date": today_start,
            "month_prefix": month_start[:7],
            "today_turns": int(today_row["turns"]),
            "today_tokens": int(today_row["tokens"]),
            "today_usd": round(float(today_row["cost_usd"]), 6),
            "month_turns": int(month_row["turns"]),
            "month_tokens": int(month_row["tokens"]),
            "month_usd": round(float(month_row["cost_usd"]), 6),
            "paid_turns_count": len(paid_costs),
            "prior_paid_count": len(prior_paid),
            "avg_paid_turn_usd": avg_paid,
            "prev_paid_avg_usd": prev_paid_avg,
            "last_turn": dict(last_row) if last_row else None,
        }

    # ------------------------------------------------------------------
    # Async wrappers (agent_loop.py and friends run inside an event loop;
    # sqlite3 is sync, so these hop to a worker thread rather than block it)
    # ------------------------------------------------------------------

    async def a_create_session(self, *args: Any, **kwargs: Any) -> str:
        return await asyncio.to_thread(self.create_session, *args, **kwargs)

    async def a_add_message(self, *args: Any, **kwargs: Any) -> int:
        return await asyncio.to_thread(self.add_message, *args, **kwargs)

    async def a_session_search(self, query: str, limit: int = 10) -> list[MessageHit]:
        return await asyncio.to_thread(self.session_search, query, limit)

    async def a_get_recent_sessions(self, n: int = 20) -> list[SessionRow]:
        return await asyncio.to_thread(self.get_recent_sessions, n)

    async def a_get_session_messages(self, session_id: str, include_compressed_away: bool = True) -> list[MessageRow]:
        return await asyncio.to_thread(self.get_session_messages, session_id, include_compressed_away)

    async def a_mark_messages_compressed_away(self, message_ids: list[int]) -> None:
        await asyncio.to_thread(self.mark_messages_compressed_away, message_ids)

    async def a_update_session_usage(self, session_id: str, token_delta: int = 0, cost_usd_delta: float = 0.0) -> None:
        await asyncio.to_thread(self.update_session_usage, session_id, token_delta, cost_usd_delta)

    async def a_end_session(self, session_id: str) -> None:
        await asyncio.to_thread(self.end_session, session_id)

    async def a_get_session(self, session_id: str) -> Optional[SessionRow]:
        return await asyncio.to_thread(self.get_session, session_id)

    async def a_record_turn_telemetry(self, **kwargs: Any) -> int:
        return await asyncio.to_thread(self.record_turn_telemetry, **kwargs)

    async def a_get_telemetry_summary(self, days: int = 30) -> dict[str, Any]:
        return await asyncio.to_thread(self.get_telemetry_summary, days)

    async def a_get_spend_snapshot(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.get_spend_snapshot)

    async def a_delete_session(self, session_id: str) -> bool:
        return await asyncio.to_thread(self.delete_session, session_id)
