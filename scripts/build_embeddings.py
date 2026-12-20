"""Compute and store embeddings for all policy chunks (SiliconFlow bge-m3).

Requires EMBEDDING_API_KEY in .env. Re-runnable: replaces existing embeddings.
Usage: python scripts/build_embeddings.py
"""

from __future__ import annotations

import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from as_agent.config import get_settings  # noqa: E402
from as_agent.db.base import init_db, session_scope  # noqa: E402
from as_agent.db.models import ChunkEmbedding, PolicyChunk  # noqa: E402

BATCH_SIZE = 32


def main() -> None:
    settings = get_settings()
    if not settings.embedding_api_key:
        raise SystemExit("EMBEDDING_API_KEY is not set in .env")
    init_db()  # creates chunk_embeddings table on existing DBs

    headers = {"Authorization": f"Bearer {settings.embedding_api_key}"}
    url = f"{settings.embedding_base_url}/embeddings"
    started = time.perf_counter()

    with session_scope() as session:
        chunks = list(session.scalars(select(PolicyChunk).order_by(PolicyChunk.id)).all())
        session.execute(delete(ChunkEmbedding))
        for start in range(0, len(chunks), BATCH_SIZE):
            batch = chunks[start : start + BATCH_SIZE]
            inputs = [f"{c.title}\n{c.content}" for c in batch]
            resp = httpx.post(
                url,
                headers=headers,
                json={"model": settings.embedding_model, "input": inputs},
                timeout=120,
            )
            resp.raise_for_status()
            data = sorted(resp.json()["data"], key=lambda d: d["index"])
            for chunk, item in zip(batch, data, strict=True):
                vec = item["embedding"]
                session.add(
                    ChunkEmbedding(
                        chunk_id=chunk.id,
                        model=settings.embedding_model,
                        dim=len(vec),
                        vector=struct.pack(f"<{len(vec)}f", *vec),
                    )
                )
            print(f"embedded {min(start + BATCH_SIZE, len(chunks))}/{len(chunks)}", flush=True)

    print(f"done: {len(chunks)} chunks with {settings.embedding_model} in {time.perf_counter() - started:.1f}s")


if __name__ == "__main__":
    main()
