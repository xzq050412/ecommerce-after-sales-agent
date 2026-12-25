"""Vector layer of long-term memory: embedded historical dialogue snippets.

- write: after each turn, store a compact user/assistant dialogue fragment with its
  bge-m3 embedding (float32 BLOB) keyed by (user_id, kind="dialogue", key)
- read:  for the current user query, embed the query and return the most similar
  non-expired fragments for that user (cosine >= VECTOR_MIN_SCORE)
- graceful degradation: no embedding key / API failure / DISABLE_VECTOR_MEMORY=1 ->
  writes are skipped and recall returns [] (structured memory still works)
"""

from __future__ import annotations

import hashlib
import os
import struct
from datetime import datetime, timedelta

from sqlalchemy import delete, select

from as_agent.db.base import session_scope
from as_agent.db.models import MemoryVector
from as_agent.domain.clock import sim_now
from as_agent.memory.store import mask_pii
from as_agent.rag.retriever import embed_query

DIALOGUE_TTL_DAYS = 30
VECTOR_MIN_SCORE = 0.45
VECTOR_TOP_K = 2


def embed_text(text: str) -> list[float] | None:
    """Embedding hook (monkeypatched in offline tests)."""
    return embed_query(text)


def _disabled() -> bool:
    return os.environ.get("DISABLE_VECTOR_MEMORY") == "1"


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def forget_expired(now: datetime | None = None) -> int:
    now = now or sim_now()
    with session_scope() as session:
        result = session.execute(
            delete(MemoryVector).where(MemoryVector.expires_at.is_not(None), MemoryVector.expires_at < now)
        )
        return int(result.rowcount or 0)


def record_dialogue(
    user_id: str,
    user_text: str,
    answer: str,
    *,
    ttl_days: int = DIALOGUE_TTL_DAYS,
    now: datetime | None = None,
) -> bool:
    """Store one embedded dialogue fragment. Returns True if an embedding was stored."""
    if _disabled() or not user_id or not (answer or "").strip():
        return False
    now = now or sim_now()
    content = mask_pii(f"用户：{(user_text or '')[:120]}｜客服：{answer[:180]}")[:300]
    key = "dlg-" + hashlib.sha1(f"{user_id}|{content}".encode("utf-8", errors="ignore")).hexdigest()[:12]
    vec = embed_text(content)
    if not vec:
        return False
    blob = struct.pack(f"<{len(vec)}f", *vec)
    expires_at = now + timedelta(days=ttl_days) if ttl_days else None
    with session_scope() as session:
        existing = session.scalars(
            select(MemoryVector).where(
                MemoryVector.user_id == user_id, MemoryVector.kind == "dialogue", MemoryVector.key == key
            )
        ).first()
        if existing is not None:
            existing.content = content
            existing.dim = len(vec)
            existing.vector = blob
            existing.updated_at = now
            existing.expires_at = expires_at
        else:
            session.add(
                MemoryVector(
                    user_id=user_id, kind="dialogue", key=key, content=content,
                    dim=len(vec), vector=blob, created_at=now, updated_at=now, expires_at=expires_at,
                )
            )
    return True


def recall_dialogue(
    user_id: str,
    query: str,
    *,
    top_k: int = VECTOR_TOP_K,
    min_score: float = VECTOR_MIN_SCORE,
    now: datetime | None = None,
) -> list[dict]:
    """Semantic recall of this user's non-expired dialogue fragments. [] if unavailable."""
    if _disabled() or not user_id or not (query or "").strip():
        return []
    now = now or sim_now()
    forget_expired(now)
    with session_scope() as session:
        rows = list(
            session.scalars(
                select(MemoryVector).where(
                    MemoryVector.user_id == user_id,
                    MemoryVector.kind == "dialogue",
                    (MemoryVector.expires_at.is_(None)) | (MemoryVector.expires_at >= now),
                )
            ).all()
        )
        if not rows:
            return []
        snapshot = [(r.key, r.content, r.dim, r.vector) for r in rows]
    qvec = embed_text(query)
    if not qvec:
        return []
    scored: list[dict] = []
    for key, content, dim, blob in snapshot:
        vec = list(struct.unpack(f"<{dim}f", blob))
        score = _cosine(qvec, vec)
        if score >= min_score:
            scored.append({"key": key, "content": content, "score": round(score, 4)})
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]
