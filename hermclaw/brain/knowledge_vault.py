"""Private Local Knowledge Vault: extract, chunk, scan, and index user documents into HybridRAGEngine."""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import time
from typing import Any, Optional
import uuid
import xml.etree.ElementTree as ET
import zipfile

import structlog

logger = structlog.get_logger(__name__)

SUPPORTED_VAULT_EXTENSIONS = {
    ".pdf",
    ".txt",
    ".md",
    ".markdown",
    ".log",
    ".rst",
    ".csv",
    ".tsv",
    ".json",
    ".yaml",
    ".yml",
    ".html",
    ".htm",
    ".docx",
}

MAX_VAULT_FILE_BYTES = 25 * 1024 * 1024  # 25 MB per document


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip = False
        elif tag.lower() in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self._parts.append(data.strip() + " ")

    def text(self) -> str:
        raw = "".join(self._parts)
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def sanitize_vault_filename(filename: str) -> str:
    """Produce a safe filesystem basename stripped of path traversal components."""
    base = Path(str(filename or "document.txt")).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not cleaned:
        cleaned = "document.txt"
    return cleaned[:120]


def extract_document_segments(
    *,
    filename: str,
    raw_bytes: bytes,
    max_pages: int = 200,
) -> list[tuple[Optional[int], str]]:
    """Extract clean text segments ``[(page_num_or_None, text), ...]`` from supported file types."""
    if not raw_bytes:
        return []
    suffix = Path(filename).suffix.lower()

    if suffix == ".pdf":
        import fitz  # PyMuPDF (bundled core dependency)

        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        try:
            segments: list[tuple[Optional[int], str]] = []
            page_limit = min(doc.page_count, max(1, int(max_pages)))
            for idx in range(page_limit):
                txt = (doc[idx].get_text() or "").strip()
                if txt:
                    segments.append((idx + 1, txt))
            return segments
        finally:
            doc.close()

    if suffix == ".docx":
        segments = []
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("Invalid .docx archive: missing word/document.xml.")
            xml_data = zf.read("word/document.xml")
        root = ET.fromstring(xml_data)
        paragraphs: list[str] = []
        for p in root.iter():
            if p.tag.endswith("}p"):
                runs = [el.text for el in p.iter() if el.tag.endswith("}t") and el.text]
                line = "".join(runs).strip()
                if line:
                    paragraphs.append(line)
        joined = "\n\n".join(paragraphs).strip()
        return [(None, joined)] if joined else []

    if suffix in (".html", ".htm"):
        parser = _HTMLTextExtractor()
        parser.feed(raw_bytes.decode("utf-8", errors="replace"))
        txt = parser.text()
        return [(None, txt)] if txt else []

    if suffix == ".json":
        decoded = raw_bytes.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(decoded)
            txt = json.dumps(parsed, indent=2, ensure_ascii=False)
        except Exception:
            txt = decoded
        return [(None, txt.strip())] if txt.strip() else []

    # Plain-text & structured text (.txt, .md, .csv, .tsv, .yaml, .yml, .log, .rst)
    if b"\x00" in raw_bytes[:4096]:
        raise ValueError(f"Unsupported binary payload for '{Path(filename).name}'.")
    decoded = raw_bytes.decode("utf-8", errors="replace").strip()
    return [(None, decoded)] if decoded else []


def chunk_segment_text(text: str, *, chunk_size: int = 1200, overlap: int = 150) -> list[str]:
    clean = str(text or "").strip()
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    out: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(clean):
        end = min(start + chunk_size, len(clean))
        part = clean[start:end].strip()
        if part:
            out.append(part)
        if end >= len(clean):
            break
        start += step
    return out


class KnowledgeVault:
    """Manages private local uploaded documents backed by HybridRAGEngine."""

    def __init__(self, vault_dir: Path, rag_engine: Any) -> None:
        self.vault_dir = Path(vault_dir).resolve()
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.rag_engine = rag_engine

    async def ingest_bytes(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Validate, extract, injection-scan, store locally, and index a private file."""
        clean_name = sanitize_vault_filename(filename)
        suffix = Path(clean_name).suffix.lower()
        if suffix not in SUPPORTED_VAULT_EXTENSIONS:
            supported_str = ", ".join(sorted(SUPPORTED_VAULT_EXTENSIONS))
            raise ValueError(f"Unsupported file type '{suffix or 'unknown'}'. Supported: {supported_str}")
        if not raw_bytes:
            raise ValueError("Uploaded file is empty.")
        if len(raw_bytes) > MAX_VAULT_FILE_BYTES:
            raise ValueError(f"File exceeds {MAX_VAULT_FILE_BYTES // (1024 * 1024)} MB safety limit.")

        segments = extract_document_segments(filename=clean_name, raw_bytes=raw_bytes)
        if not segments:
            raise ValueError(f"No readable text could be extracted from '{clean_name}'.")

        doc_id = f"vdoc_{uuid.uuid4().hex[:10]}"
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        stored_path = (self.vault_dir / f"{doc_id}_{clean_name}").resolve()
        if not stored_path.is_relative_to(self.vault_dir):
            raise ValueError("Unsafe destination path rejected.")
        stored_path.write_bytes(raw_bytes)

        # Prompt-injection pre-scan via TrustDNAEngine so suspicious files are clearly flagged
        taint_warnings: list[str] = []
        try:
            from hermclaw.sentinel.trust_dna import TrustDNAEngine

            scanner = TrustDNAEngine()
            for _, seg_text in segments:
                for hit in scanner.scan_content(seg_text):
                    if hit not in taint_warnings:
                        taint_warnings.append(hit)
        except Exception:
            pass

        clean_tags = [str(t).strip()[:32] for t in (tags or []) if str(t).strip()][:10]
        total_chunks = 0
        page_count = max((p for p, _ in segments if p is not None), default=0)

        for seg_idx, (page_num, seg_text) in enumerate(segments):
            chunks = chunk_segment_text(seg_text, chunk_size=1200, overlap=150)
            for c_idx, chunk in enumerate(chunks):
                chunk_id = f"vault:{doc_id}:s{seg_idx}:c{c_idx}"
                page_label = f" (Page {page_num})" if page_num is not None else ""
                title = f"{clean_name}{page_label} [{c_idx + 1}/{len(chunks)}]"
                await self.rag_engine.index_document(
                    doc_id=chunk_id,
                    source="vault",
                    title=title,
                    content=chunk,
                    metadata={
                        "doc_id": doc_id,
                        "filename": clean_name,
                        "page": page_num,
                        "chunk_index": total_chunks,
                        "sha256": sha256,
                        "tags": clean_tags,
                    },
                )
                total_chunks += 1

        record = {
            "doc_id": doc_id,
            "filename": clean_name,
            "extension": suffix,
            "size_bytes": len(raw_bytes),
            "sha256": sha256,
            "page_count": page_count,
            "chunk_count": total_chunks,
            "tags": clean_tags,
            "injection_warnings": taint_warnings,
            "stored_path": str(stored_path),
            "created_at": time.time(),
        }
        self.rag_engine.save_vault_file(record)
        return record

    async def ingest_local_folder(
        self,
        folder_path: Path,
        *,
        max_files: int = 40,
    ) -> dict[str, Any]:
        """Recursively scan a local folder and ingest supported non-hidden files."""
        root = Path(folder_path).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            raise ValueError(f"Folder not found: {folder_path}")

        imported: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for path in sorted(root.rglob("*")):
            if len(imported) >= max_files:
                break
            if not path.is_file():
                continue
            if any(part.startswith(".") or part in ("node_modules", "__pycache__", ".venv", "venv") for part in path.parts):
                continue
            if path.suffix.lower() not in SUPPORTED_VAULT_EXTENSIONS:
                continue
            try:
                raw = path.read_bytes()
                rec = await self.ingest_bytes(filename=path.name, raw_bytes=raw, tags=["folder-import"])
                imported.append(rec)
            except Exception as exc:
                skipped.append({"filename": path.name, "error": str(exc)})

        return {
            "folder": str(root),
            "imported_count": len(imported),
            "skipped_count": len(skipped),
            "imported": imported,
            "skipped": skipped,
        }

    def list_documents(self) -> list[dict[str, Any]]:
        return self.rag_engine.list_vault_files()

    def delete_document(self, doc_id: str) -> bool:
        rec = self.rag_engine.get_vault_file(doc_id)
        deleted = self.rag_engine.delete_vault_file(doc_id)
        if rec and rec.get("stored_path"):
            p = Path(rec["stored_path"])
            try:
                if p.exists() and p.resolve().is_relative_to(self.vault_dir):
                    p.unlink()
            except Exception as exc:
                logger.debug("vault.unlink_failed", doc_id=doc_id, error=str(exc))
        return deleted

    async def search(self, query: str, *, limit: int = 6) -> list[dict[str, Any]]:
        clean = str(query or "").strip()
        if not clean:
            return []
        hits = await self.rag_engine.query(query=clean, sources=["vault"], limit=max(1, min(limit, 20)))
        out: list[dict[str, Any]] = []
        for h in hits:
            d = h.to_dict()
            meta = d.get("metadata") or {}
            d["doc_id"] = meta.get("doc_id") or ""
            d["filename"] = meta.get("filename") or d.get("title") or "Document"
            d["page"] = meta.get("page")
            out.append(d)
        return out
