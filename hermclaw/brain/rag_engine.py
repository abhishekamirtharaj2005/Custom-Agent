"""Hybrid RAG Engine for Hermclaw.

Provides unified dense (vector cosine similarity) + sparse (SQLite FTS5 BM25)
retrieval across three critical knowledge domains:
1. Skills Index: All loaded and crystallized skills (playbooks, triggers, instructions).
2. Workspace Index: Active project source files, configs, documentation, and scripts.
3. Solution Episodes: Past successful multi-step problem resolutions and bug fixes.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

import structlog

logger = structlog.get_logger(__name__)

_RAG_SCHEMA = """
CREATE TABLE IF NOT EXISTS rag_documents (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,  -- 'skills', 'workspace', 'solutions'
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    metadata TEXT DEFAULT '{}',
    embedding TEXT,
    updated_at REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(
    id, source, title, content,
    content='rag_documents',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS rag_docs_ai AFTER INSERT ON rag_documents BEGIN
    INSERT INTO rag_fts(rowid, id, source, title, content)
    VALUES (new.rowid, new.id, new.source, new.title, new.content);
END;

CREATE TRIGGER IF NOT EXISTS rag_docs_ad AFTER DELETE ON rag_documents BEGIN
    INSERT INTO rag_fts(rag_fts, rowid, id, source, title, content)
    VALUES ('delete', old.rowid, old.id, old.source, old.title, old.content);
END;

CREATE TRIGGER IF NOT EXISTS rag_docs_au AFTER UPDATE ON rag_documents BEGIN
    INSERT INTO rag_fts(rag_fts, rowid, id, source, title, content)
    VALUES ('delete', old.rowid, old.id, old.source, old.title, old.content);
    INSERT INTO rag_fts(rowid, id, source, title, content)
    VALUES (new.rowid, new.id, new.source, new.title, new.content);
END;

CREATE TABLE IF NOT EXISTS vault_files (
    doc_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    extension TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    page_count INTEGER DEFAULT 0,
    chunk_count INTEGER DEFAULT 0,
    tags TEXT DEFAULT '[]',
    injection_warnings TEXT DEFAULT '[]',
    stored_path TEXT DEFAULT '',
    created_at REAL NOT NULL
);
"""


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclasses.dataclass
class RAGSearchResult:
    id: str
    source: str
    title: str
    content: str
    score: float
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "title": self.title,
            "content": self.content,
            "score": round(self.score, 4),
            "metadata": self.metadata,
        }


class HybridRAGEngine:
    """Production-grade hybrid search engine supporting dense + sparse retrieval."""

    def __init__(self, db_path: Path, vector_memory: Optional[Any] = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_RAG_SCHEMA)
        self.vector_memory = vector_memory

    def close(self) -> None:
        try:
            self._db.close()
        except Exception:
            pass

    async def _embed(self, text: str) -> Optional[list[float]]:
        if self.vector_memory and hasattr(self.vector_memory, "_get_embedding"):
            try:
                emb = await self.vector_memory._get_embedding(text)
                if emb:
                    return emb
            except Exception as e:
                logger.debug("rag.embed_failed", error=str(e))
        from hermclaw.brain.memory.local_embed import local_semantic_embed

        return local_semantic_embed(text)

    # -------------------------------------------------------------------------
    # Indexing API
    # -------------------------------------------------------------------------

    async def index_document(
        self,
        doc_id: str,
        source: str,
        title: str,
        content: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> str:
        """Upsert a document into the hybrid RAG index."""
        content_clean = content.strip()
        if not content_clean:
            return doc_id

        meta = metadata or {}
        embedding = await self._embed(f"{title}\n{content_clean[:1000]}")
        embedding_json = json.dumps(embedding) if embedding else None

        now = time.time()
        with self._db:
            self._db.execute(
                """
                INSERT INTO rag_documents (id, source, title, content, metadata, embedding, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source=excluded.source,
                    title=excluded.title,
                    content=excluded.content,
                    metadata=excluded.metadata,
                    embedding=excluded.embedding,
                    updated_at=excluded.updated_at
                """,
                (doc_id, source, title, content_clean, json.dumps(meta), embedding_json, now),
            )
        return doc_id

    async def index_skill(self, name: str, description: str, body: str, metadata: Optional[dict] = None) -> str:
        """Index a skill into the skills partition."""
        doc_id = f"skill:{name}"
        meta = metadata or {}
        meta["name"] = name
        meta["description"] = description
        text_payload = f"Skill: {name}\nDescription: {description}\n\n{body}"
        return await self.index_document(
            doc_id=doc_id,
            source="skills",
            title=f"Skill: {name}",
            content=text_payload,
            metadata=meta,
        )

    async def index_solution(self, goal: str, solution_summary: str, session_id: str = "") -> str:
        """Index a completed task solution into the solutions partition."""
        import uuid
        doc_id = f"solution:{uuid.uuid4().hex[:8]}"
        content = f"Goal: {goal}\n\nSolution Summary:\n{solution_summary}"
        return await self.index_document(
            doc_id=doc_id,
            source="solutions",
            title=f"Solution: {goal[:60]}",
            content=content,
            metadata={"session_id": session_id, "goal": goal},
        )

    async def index_workspace_file(self, file_path: Path, content: str) -> list[str]:
        """Index a workspace source file, splitting large files into chunks."""
        file_path = Path(file_path)
        chunks = self._chunk_file_content(content, chunk_size=1200, overlap=150)
        indexed_ids = []
        for idx, chunk in enumerate(chunks):
            doc_id = f"file:{file_path.as_posix()}:{idx}"
            title = f"{file_path.name} (chunk {idx + 1}/{len(chunks)})"
            await self.index_document(
                doc_id=doc_id,
                source="workspace",
                title=title,
                content=chunk,
                metadata={"file_path": file_path.as_posix(), "chunk_index": idx, "total_chunks": len(chunks)},
            )
            indexed_ids.append(doc_id)
        return indexed_ids

    def _chunk_file_content(self, text: str, chunk_size: int = 1200, overlap: int = 150) -> list[str]:
        if len(text) <= chunk_size:
            return [text]
        chunks = []
        start = 0
        while start < len(text):
            end = min(start + chunk_size, len(text))
            chunk = text[start:end]
            chunks.append(chunk)
            if end >= len(text):
                break
            start += chunk_size - overlap
        return chunks

    # -------------------------------------------------------------------------
    # Search API
    # -------------------------------------------------------------------------

    async def query(
        self,
        query: str,
        sources: Optional[list[str]] = None,
        limit: int = 5,
        min_score: float = 0.05,
    ) -> list[RAGSearchResult]:
        """Hybrid search combining vector cosine distance + FTS5 full-text ranking."""
        query_clean = query.strip()
        if not query_clean:
            return []

        active_sources = sources or ["vault", "skills", "workspace", "solutions"]
        query_embedding = await self._embed(query_clean)

        # 1. FTS5 sparse search
        fts_matches = self._search_fts(query_clean, active_sources, limit * 2)

        # 2. Vector dense search
        vector_matches = []
        if query_embedding:
            vector_matches = self._search_vector(query_embedding, active_sources, limit * 2)

        # 3. Normalized Hybrid Scoring
        combined_scores: dict[str, dict[str, Any]] = {}

        for rank, item in enumerate(fts_matches):
            doc_id = item["id"]
            sparse_score = 1.0 / (1.0 + rank)
            combined_scores[doc_id] = {
                "item": item,
                "score": sparse_score,
            }

        for rank, (sim, item) in enumerate(vector_matches):
            doc_id = item["id"]
            dense_score = (1.0 / (1.0 + rank)) * 0.3 + sim * 0.7
            if doc_id in combined_scores:
                combined_scores[doc_id]["score"] = (combined_scores[doc_id]["score"] * 0.4) + (dense_score * 0.6)
            else:
                combined_scores[doc_id] = {
                    "item": item,
                    "score": dense_score,
                }

        # If neither FTS nor Vector found items, fallback to LIKE search
        if not combined_scores:
            like_matches = self._search_like(query_clean, active_sources, limit)
            for idx, item in enumerate(like_matches):
                combined_scores[item["id"]] = {"item": item, "score": 1.0 / (1.0 + idx)}

        # Sort and build final results
        sorted_results = sorted(combined_scores.values(), key=lambda x: x["score"], reverse=True)
        results: list[RAGSearchResult] = []
        for entry in sorted_results[:limit]:
            score = entry["score"]
            if score < min_score:
                continue
            row = entry["item"]
            meta = {}
            if "metadata" in row and row["metadata"]:
                try:
                    meta = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else row["metadata"]
                except Exception:
                    meta = {}
            results.append(
                RAGSearchResult(
                    id=row["id"],
                    source=row["source"],
                    title=row["title"],
                    content=row["content"],
                    score=score,
                    metadata=meta,
                )
            )
        return results

    def _search_fts(self, query: str, sources: list[str], limit: int) -> list[dict]:
        words = re.findall(r"\w+", query)
        if not words:
            return []
        fts_query = " OR ".join(f'"{w}"*' for w in words[:8])
        source_placeholders = ",".join("?" for _ in sources)
        try:
            sql = f"""
                SELECT rd.* FROM rag_fts rf
                JOIN rag_documents rd ON rf.id = rd.id
                WHERE rag_fts MATCH ? AND rd.source IN ({source_placeholders})
                ORDER BY rank LIMIT ?
            """
            params = [fts_query] + sources + [limit]
            rows = self._db.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.debug("rag.fts_failed", error=str(e))
            return []

    def _search_vector(self, query_embedding: list[float], sources: list[str], limit: int) -> list[tuple[float, dict]]:
        source_placeholders = ",".join("?" for _ in sources)
        sql = f"""
            SELECT * FROM rag_documents
            WHERE embedding IS NOT NULL AND source IN ({source_placeholders})
        """
        rows = self._db.execute(sql, sources).fetchall()
        scored = []
        for r in rows:
            try:
                emb = json.loads(r["embedding"])
                sim = _cosine_similarity(query_embedding, emb)
                scored.append((sim, dict(r)))
            except Exception:
                continue
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:limit]

    def _search_like(self, query: str, sources: list[str], limit: int) -> list[dict]:
        words = re.findall(r"\w+", query)
        if not words:
            return []
        term = words[0]
        source_placeholders = ",".join("?" for _ in sources)
        sql = f"""
            SELECT * FROM rag_documents
            WHERE (title LIKE ? OR content LIKE ?) AND source IN ({source_placeholders})
            LIMIT ?
        """
        params = [f"%{term}%", f"%{term}%"] + sources + [limit]
        rows = self._db.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def format_context_block(self, results: list[RAGSearchResult]) -> str:
        """Format retrieved documents into a compact, high-value prompt block."""
        if not results:
            return ""
        lines = ["[Knowledge & Memory Retrieval (RAG)]"]
        for idx, res in enumerate(results, 1):
            source_tag = res.source.upper()
            lines.append(f"### Result {idx} [{source_tag}]: {res.title} (Relevance: {res.score:.2f})")
            snippet = res.content.strip()
            if len(snippet) > 800:
                snippet = snippet[:797] + "..."
            lines.append(snippet)
            lines.append("")
        return "\n".join(lines).strip()

    def save_vault_file(self, record: dict[str, Any]) -> None:
        with self._db:
            self._db.execute(
                """
                INSERT INTO vault_files (
                    doc_id, filename, extension, size_bytes, sha256,
                    page_count, chunk_count, tags, injection_warnings, stored_path, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    filename=excluded.filename,
                    extension=excluded.extension,
                    size_bytes=excluded.size_bytes,
                    sha256=excluded.sha256,
                    page_count=excluded.page_count,
                    chunk_count=excluded.chunk_count,
                    tags=excluded.tags,
                    injection_warnings=excluded.injection_warnings,
                    stored_path=excluded.stored_path,
                    created_at=excluded.created_at
                """,
                (
                    record["doc_id"],
                    record["filename"],
                    record["extension"],
                    int(record.get("size_bytes", 0)),
                    str(record.get("sha256", "")),
                    int(record.get("page_count", 0)),
                    int(record.get("chunk_count", 0)),
                    json.dumps(record.get("tags") or []),
                    json.dumps(record.get("injection_warnings") or []),
                    str(record.get("stored_path", "")),
                    float(record.get("created_at", time.time())),
                ),
            )

    @staticmethod
    def _row_to_vault_dict(row: sqlite3.Row) -> dict[str, Any]:
        tags = []
        warnings = []
        try:
            tags = json.loads(row["tags"] or "[]")
        except Exception:
            pass
        try:
            warnings = json.loads(row["injection_warnings"] or "[]")
        except Exception:
            pass
        return {
            "doc_id": row["doc_id"],
            "filename": row["filename"],
            "extension": row["extension"],
            "size_bytes": int(row["size_bytes"] or 0),
            "sha256": row["sha256"],
            "page_count": int(row["page_count"] or 0),
            "chunk_count": int(row["chunk_count"] or 0),
            "tags": tags,
            "injection_warnings": warnings,
            "stored_path": row["stored_path"],
            "created_at": float(row["created_at"] or 0.0),
        }

    def list_vault_files(self) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT * FROM vault_files ORDER BY created_at DESC").fetchall()
        return [self._row_to_vault_dict(r) for r in rows]

    def get_vault_file(self, doc_id: str) -> Optional[dict[str, Any]]:
        row = self._db.execute("SELECT * FROM vault_files WHERE doc_id = ?", (doc_id,)).fetchone()
        return self._row_to_vault_dict(row) if row else None

    def delete_vault_file(self, doc_id: str) -> bool:
        with self._db:
            self._db.execute("DELETE FROM rag_documents WHERE id LIKE ?", (f"vault:{doc_id}:%",))
            cur = self._db.execute("DELETE FROM vault_files WHERE doc_id = ?", (doc_id,))
        return cur.rowcount > 0

    def get_stats(self) -> dict[str, Any]:
        """Return counts of indexed items across sources."""
        try:
            rows = self._db.execute("SELECT source, count(*) as cnt FROM rag_documents GROUP BY source").fetchall()
            counts = {r["source"]: r["cnt"] for r in rows}
            vault_files_row = self._db.execute("SELECT count(*) as cnt FROM vault_files").fetchone()
            vault_files_cnt = int(vault_files_row["cnt"]) if vault_files_row else 0
            total = sum(counts.values())
            return {
                "total_documents": total,
                "vault_files_count": vault_files_cnt,
                "vault_documents_indexed": counts.get("vault", 0),
                "skills_indexed": counts.get("skills", 0),
                "workspace_files_indexed": counts.get("workspace", 0),
                "solutions_indexed": counts.get("solutions", 0),
            }
        except Exception:
            return {
                "total_documents": 0,
                "vault_files_count": 0,
                "vault_documents_indexed": 0,
                "skills_indexed": 0,
                "workspace_files_indexed": 0,
                "solutions_indexed": 0,
            }
