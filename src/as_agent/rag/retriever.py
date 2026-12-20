"""Hybrid policy retrieval: BM25 + vector (bge-m3 via SiliconFlow) -> RRF -> rerank (bge-reranker-v2-m3).

Falls back to BM25-only when no embedding key/index/network is available.
Returns [] when the best rerank score is below the relevance threshold (the agent
should then abstain instead of making up rules).
"""

from __future__ import annotations

import struct
from typing import Any

import httpx
from rank_bm25 import BM25Okapi
from sqlalchemy import select
from sqlalchemy.orm import Session

from as_agent.config import get_settings
from as_agent.db.models import ChunkEmbedding, PolicyChunk
from as_agent.rag.bm25_index import tokenize

RRF_K = 60
CANDIDATE_K = 12
RERANK_MIN_SCORE = 0.05

_query_embed_cache: dict[str, list[float]] = {}


def _headers() -> dict[str, str]:
    settings = get_settings()
    return {"Authorization": f"Bearer {settings.embedding_api_key}", "Content-Type": "application/json"}


def embed_query(text: str) -> list[float] | None:
    """Embed a single query text (cached in-process). Returns None if unavailable."""
    settings = get_settings()
    if not settings.embedding_api_key:
        return None
    cache_key = f"{settings.embedding_base_url}|{settings.embedding_model}|{text}"
    if cache_key in _query_embed_cache:
        return _query_embed_cache[cache_key]
    try:
        resp = httpx.post(
            f"{settings.embedding_base_url}/embeddings",
            headers=_headers(),
            json={"model": settings.embedding_model, "input": [text]},
            timeout=30,
        )
        resp.raise_for_status()
        vec = resp.json()["data"][0]["embedding"]
    except Exception:
        return None
    _query_embed_cache[cache_key] = vec
    return vec


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _rerank(query: str, candidates: list[dict], top_k: int) -> list[dict] | None:
    settings = get_settings()
    if not settings.embedding_api_key or not candidates:
        return None
    payload: dict[str, Any] = {
        "model": settings.rerank_model,
        "query": query,
        "documents": [f"{c['title']}\n{c['content']}" for c in candidates],
        "top_n": min(top_k, len(candidates)),
        "return_documents": False,
    }
    try:
        resp = httpx.post(f"{settings.embedding_base_url}/rerank", headers=_headers(), json=payload, timeout=30)
        resp.raise_for_status()
        results = resp.json()["results"]
    except Exception:
        return None
    out: list[dict] = []
    for item in results:
        doc = dict(candidates[item["index"]])
        doc["rerank_score"] = round(float(item["relevance_score"]), 4)
        out.append(doc)
    return out


def _load_vectors(session: Session) -> dict[int, list[float]]:
    rows = session.scalars(select(ChunkEmbedding)).all()
    vectors: dict[int, list[float]] = {}
    for row in rows:
        dim = row.dim
        vectors[row.chunk_id] = list(struct.unpack(f"<{dim}f", row.vector))
    return vectors


def _chunk_dict(c: PolicyChunk) -> dict:
    return {
        "chunk_id": c.id,
        "doc_id": c.doc_id,
        "title": c.title,
        "category": c.category,
        "doc_type": c.doc_type,
        "chunk_index": c.chunk_index,
        "content": c.content,
    }


def search_policy_hybrid(
    session: Session,
    query: str,
    category: str | None = None,
    top_k: int = 4,
    *,
    use_rerank: bool = True,
    rerank_min_score: float = RERANK_MIN_SCORE,
) -> dict:
    """Returns {"results": [...], "retrieval": str, "candidates": n}."""
    top_k = max(1, min(int(top_k), 10))
    chunks = list(session.scalars(select(PolicyChunk)).all())
    if category:
        chunks = [c for c in chunks if c.category in (category, "全品类")]
    if not chunks:
        return {"results": [], "retrieval": "none", "candidates": 0}

    # --- BM25 ranking ---
    corpus = [tokenize(c.content) + tokenize(c.title) * 3 for c in chunks]
    bm25 = BM25Okapi(corpus)
    bm25_raw = [float(s) * (0.7 if c.doc_type == "product_faq" else 1.0) for c, s in zip(chunks, bm25.get_scores(tokenize(query)), strict=True)]
    bm25_order = sorted(range(len(chunks)), key=lambda i: bm25_raw[i], reverse=True)
    bm25_rank = {idx: rank for rank, idx in enumerate(bm25_order, start=1) if bm25_raw[idx] > 0}

    # --- vector ranking ---
    vec_rank: dict[int, int] = {}
    qvec = embed_query(query)
    if qvec is not None:
        vectors = _load_vectors(session)
        cos = [(_cosine(qvec, vectors[c.id]) if c.id in vectors else -1.0) for c in chunks]
        vec_order = sorted(range(len(chunks)), key=lambda i: cos[i], reverse=True)
        vec_rank = {idx: rank for rank, idx in enumerate(vec_order, start=1) if cos[idx] > -1.0}

    # --- RRF fusion of top candidates ---
    bm25_top = [idx for idx in bm25_order if idx in bm25_rank][:CANDIDATE_K]
    vec_top = [idx for idx in sorted(vec_rank, key=lambda i: vec_rank[i])][:CANDIDATE_K]
    pool = list(dict.fromkeys(bm25_top + vec_top))
    fused: list[tuple[int, float]] = []
    for idx in pool:
        score = 0.0
        if idx in bm25_rank:
            score += 1.0 / (RRF_K + bm25_rank[idx])
        if idx in vec_rank:
            score += 1.0 / (RRF_K + vec_rank[idx])
        fused.append((idx, score))
    fused.sort(key=lambda pair: pair[1], reverse=True)
    candidates = []
    for idx, rrf in fused[:CANDIDATE_K]:
        item = _chunk_dict(chunks[idx])
        item["rrf_score"] = round(rrf, 6)
        candidates.append(item)

    if qvec is None:
        retrieval = "bm25"
        results = candidates[:top_k]
        for r in results:
            r["score"] = round(bm25_raw[[i for i in range(len(chunks)) if chunks[i].id == r["chunk_id"]][0]], 4)
        return {"results": results, "retrieval": retrieval, "candidates": len(candidates)}

    # --- rerank ---
    if use_rerank:
        reranked = _rerank(query, candidates, top_k)
        if reranked is not None:
            filtered = [r for r in reranked if r["rerank_score"] >= rerank_min_score]
            for r in filtered:
                r["score"] = r["rerank_score"]
            return {"results": filtered, "retrieval": "hybrid+rerank", "candidates": len(candidates)}

    results = candidates[:top_k]
    for r in results:
        r["score"] = r["rrf_score"]
    return {"results": results, "retrieval": "hybrid", "candidates": len(candidates)}
