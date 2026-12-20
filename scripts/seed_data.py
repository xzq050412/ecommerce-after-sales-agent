"""Generate the deterministic simulated database.

Usage:
    python scripts/seed_data.py            # drop & recreate tables, then seed data/after_sales.db
    python scripts/seed_data.py --keep     # seed without dropping (will duplicate rows if not empty)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from as_agent.db.base import drop_db, init_db, session_scope  # noqa: E402
from as_agent.seed.generator import seed_all  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the simulated after-sales database")
    parser.add_argument("--keep", action="store_true", help="do not drop existing tables first")
    parser.add_argument("--seed", type=int, default=42, help="random seed (default 42)")
    args = parser.parse_args()

    if not args.keep:
        drop_db()
    init_db()
    with session_scope() as session:
        stats = seed_all(session, rng_seed=args.seed)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
