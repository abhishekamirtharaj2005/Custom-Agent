"""Zero-server local semantic embeddings using concept normalization, stemming, and feature hashing.

Requires zero external ML frameworks or daemons: maps normalized stems, domain concept
clusters, word bigrams, and subword 3-grams onto a unit-length 256-dim dense float vector.
"""

from __future__ import annotations

import hashlib
import math
import re
import zlib

DEFAULT_LOCAL_EMBED_DIM = 256

_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "had", "has",
    "have", "he", "her", "his", "how", "i", "if", "in", "into", "is", "it", "its", "me",
    "my", "no", "not", "of", "on", "or", "our", "out", "she", "so", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "to", "too", "us", "was", "we", "were",
    "what", "when", "where", "which", "who", "why", "will", "with", "you", "your",
})

_SYNONYM_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("auth", ("auth", "authenticate", "authentication", "login", "signin", "jwt", "oauth", "token", "credential", "password", "passkey", "session")),
    ("deploy", ("deploy", "deployment", "deploying", "release", "publish", "ship", "rollout", "staging", "production", "prod", "container", "docker")),
    ("budget", ("budget", "cost", "price", "pricing", "spend", "billing", "expense", "usd", "quota", "limit")),
    ("image", ("image", "img", "photo", "picture", "pic", "screenshot", "screen", "display", "wallpaper", "background", "png", "jpg", "webp")),
    ("audio", ("audio", "voice", "speech", "speak", "transcribe", "transcription", "stt", "tts", "whisper", "ogg", "mp3", "wav", "microphone", "mic")),
    ("document", ("doc", "document", "pdf", "paper", "report", "markdown", "notes", "text", "excerpt", "summary", "summarize")),
    ("schedule", ("schedule", "cron", "timer", "alarm", "remind", "reminder", "heartbeat", "periodic", "interval", "recurring")),
    ("error", ("error", "fail", "failure", "failed", "bug", "crash", "exception", "traceback", "fix", "heal", "recover", "recovery", "diagnose")),
    ("install", ("install", "setup", "package", "dependency", "pip", "npm", "uv", "winget", "brew", "apt", "cli")),
    ("storage", ("database", "db", "sqlite", "sql", "query", "memory", "remember", "recall", "rag", "vector", "search")),
    ("archive", ("backup", "archive", "snapshot", "zip", "compress", "compressed", "dump", "export", "tar")),
    ("messaging", ("telegram", "discord", "slack", "whatsapp", "channel", "chat", "message", "reply", "bot", "webhook")),
    ("security", ("security", "pin", "sentinel", "permission", "policy", "sandbox", "trust", "taint", "approve", "approval", "block")),
)

_TOKEN_TO_CONCEPT: dict[str, str] = {}
for _cname, _words in _SYNONYM_GROUPS:
    for _w in _words:
        _TOKEN_TO_CONCEPT[_w] = f"__concept_{_cname}__"


def stem_token(token: str) -> str:
    """Lightweight deterministic suffix stemmer shared across memory & skill deduplication."""
    w = token.lower()
    if len(w) <= 3:
        return w
    for suffix in ("ation", "ment", "ness", "ing", "ied", "ies", "ed", "er", "es", "ly", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            if suffix in ("ied", "ies"):
                return w[: -len(suffix)] + "y"
            return w[: -len(suffix)]
    return w


def _hash_feature(feature: str, dim: int) -> tuple[int, float]:
    """Map feature name to (bucket_index, signed_polarity) using two independent hashes."""
    b = feature.encode("utf-8")
    idx = zlib.crc32(b) % dim
    digest = hashlib.blake2b(b, digest_size=4).digest()
    sign = 1.0 if (digest[0] & 1) == 0 else -1.0
    return idx, sign


def local_semantic_embed(text: str, *, dim: int = DEFAULT_LOCAL_EMBED_DIM) -> list[float]:
    """Compute a normalized deterministic local semantic embedding vector of size *dim*."""
    if not text or not text.strip():
        return [0.0] * dim

    vec = [0.0] * dim
    raw_tokens = re.findall(r"[a-z0-9_]+", text.lower())
    content_words = [t for t in raw_tokens if len(t) >= 2 and t not in _STOP_WORDS]
    if not content_words:
        content_words = [t for t in raw_tokens if t]

    seen_concepts: set[str] = set()
    stems: list[str] = []

    for tok in content_words[:256]:
        st = stem_token(tok)
        stems.append(st)

        idx, sign = _hash_feature(f"w:{st}", dim)
        vec[idx] += 1.8 * sign

        concept = _TOKEN_TO_CONCEPT.get(tok) or _TOKEN_TO_CONCEPT.get(st)
        if concept and concept not in seen_concepts:
            seen_concepts.add(concept)
            c_idx, c_sign = _hash_feature(concept, dim)
            vec[c_idx] += 3.2 * c_sign

        # Subword 3-grams capture partial/morphological & typo similarity
        if len(tok) >= 3:
            padded = f"#{tok}#"
            for i in range(len(padded) - 2):
                tri = padded[i : i + 3]
                t_idx, t_sign = _hash_feature(f"g:{tri}", dim)
                vec[t_idx] += 0.35 * t_sign

    for i in range(len(stems) - 1):
        bi = f"b:{stems[i]}_{stems[i + 1]}"
        b_idx, b_sign = _hash_feature(bi, dim)
        vec[b_idx] += 0.9 * b_sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return vec
    return [round(v / norm, 6) for v in vec]


def semantic_similarity(a: str, b: str, *, dim: int = DEFAULT_LOCAL_EMBED_DIM) -> float:
    """Compute cosine similarity between local semantic embeddings of *a* and *b*."""
    va = local_semantic_embed(a, dim=dim)
    vb = local_semantic_embed(b, dim=dim)
    dot = sum(x * y for x, y in zip(va, vb))
    return max(0.0, min(1.0, dot))
