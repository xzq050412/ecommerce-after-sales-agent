#!/bin/sh
set -e

mkdir -p data traces eval_results

# First run on a fresh checkout: seed the simulated database (SQLite default in compose).
case "${DATABASE_URL:-sqlite:///data/after_sales.db}" in
  sqlite*)
    if [ ! -f data/after_sales.db ]; then
      echo "[entrypoint] seeding data/after_sales.db ..."
      python scripts/seed_data.py
    fi
    if [ "${SKIP_EMBEDDINGS:-0}" != "1" ] && [ -n "${EMBEDDING_API_KEY:-}" ]; then
      NEED=$(python - <<'PY'
import sqlite3
try:
    con = sqlite3.connect("data/after_sales.db")
    n = con.execute("select count(*) from chunk_embeddings").fetchone()[0]
    print("0" if n > 0 else "1")
except Exception:
    print("1")
PY
)
      if [ "$NEED" = "1" ]; then
        echo "[entrypoint] building policy embeddings (bge-m3) ..."
        python scripts/build_embeddings.py || echo "[entrypoint] WARNING: embedding build failed; RAG falls back to BM25-only"
      fi
    else
      echo "[entrypoint] embeddings skipped (no EMBEDDING_API_KEY or SKIP_EMBEDDINGS=1); RAG falls back to BM25-only"
    fi
    # create any tables added after an older seeded DB was produced
    python -c "from as_agent.db.base import init_db; init_db()"
    ;;
esac

exec "$@"
