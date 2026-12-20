"""Week-1 keyword retrieval (BM25) over policy chunks.

Week 2 will layer vector retrieval + rerank on top of this as hybrid search.
Chinese text is tokenized into unigrams + bigrams (no external segmenter needed).
"""

from __future__ import annotations

import re

from rank_bm25 import BM25Okapi
from sqlalchemy import select
from sqlalchemy.orm import Session

from as_agent.db.models import PolicyChunk, PolicyDoc

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for piece in _TOKEN_RE.findall(text.lower()):
        if piece.isascii():
            tokens.append(piece)
        else:
            tokens.extend(piece)  # unigrams
            tokens.extend(piece[i : i + 2] for i in range(len(piece) - 1))  # bigrams
    return tokens or ["_"]


def search_policy(session: Session, query: str, category: str | None = None, top_k: int = 5) -> list[dict]:
    """BM25 search over policy chunks. Returns [] when nothing matches (-> agent should abstain)."""
    top_k = max(1, min(int(top_k), 20))
    chunks = list(session.scalars(select(PolicyChunk)).all())
    if category:
        chunks = [c for c in chunks if c.category in (category, "全品类")]
    if not chunks:
        return []
    corpus = [tokenize(c.content) + tokenize(c.title) * 3 for c in chunks]  # title boost x3
    bm25 = BM25Okapi(corpus)
    raw_scores = bm25.get_scores(tokenize(query))
    weighted = [
        (chunk, float(score) * (0.7 if chunk.doc_type == "product_faq" else 1.0))
        for chunk, score in zip(chunks, raw_scores, strict=True)
    ]
    ranked = sorted(weighted, key=lambda pair: pair[1], reverse=True)
    results: list[dict] = []
    for chunk, score in ranked[:top_k]:
        if score <= 0:
            break
        results.append(
            {
                "doc_id": chunk.doc_id,
                "title": chunk.title,
                "category": chunk.category,
                "doc_type": chunk.doc_type,
                "chunk_index": chunk.chunk_index,
                "score": round(score, 4),
                "content": chunk.content,
            }
        )
    return results


def get_policy_doc(session: Session, doc_id: str) -> dict | None:
    doc = session.get(PolicyDoc, doc_id)
    if doc is None:
        return None
    chunks = list(
        session.scalars(
            select(PolicyChunk).where(PolicyChunk.doc_id == doc_id).order_by(PolicyChunk.chunk_index)
        ).all()
    )
    return {
        "doc_id": doc.id,
        "title": doc.title,
        "category": doc.category,
        "doc_type": doc.doc_type,
        "effective_date": doc.effective_date,
        "version": doc.version,
        "content": doc.content,
        "chunks": [{"chunk_index": c.chunk_index, "content": c.content} for c in chunks],
    }
