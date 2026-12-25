"""Shared pytest fixtures: one seeded SQLite database per test session."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from as_agent.db import base as db_base  # noqa: E402
from as_agent.db.models import Order  # noqa: E402
from as_agent.seed.generator import seed_all  # noqa: E402


@pytest.fixture(autouse=True)
def _disable_vector_memory_by_default(monkeypatch):
    """Keep tests offline: vector-memory tests explicitly re-enable it with a fake embedder."""
    monkeypatch.setenv("DISABLE_VECTOR_MEMORY", "1")


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory):
    """Seed a throwaway SQLite database once and point the app's engine at it."""
    path = tmp_path_factory.mktemp("db") / "test.db"
    url = f"sqlite:///{path.as_posix()}"
    db_base.configure_engine(url)
    db_base.drop_db()
    db_base.init_db()
    with db_base.session_scope() as session:
        stats = seed_all(session)
    yield {"url": url, "stats": stats}


@pytest.fixture()
def session(seeded_db):
    """A session whose writes are rolled back after each test."""
    s = db_base.new_session()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture()
def fresh_db(seeded_db, tmp_path):
    """A private freshly-seeded DB for tests that really write; restores the shared DB after."""
    url = f"sqlite:///{(tmp_path / 'fresh.db').as_posix()}"
    db_base.configure_engine(url)
    db_base.drop_db()
    db_base.init_db()
    with db_base.session_scope() as session:
        seed_all(session)
    try:
        yield url
    finally:
        db_base.configure_engine(seeded_db["url"])


def orders_with_tag(session, tag: str) -> list[Order]:
    return [o for o in session.scalars(select(Order)).all() if tag in (o.tags or [])]


def order_with_tag(session, tag: str) -> Order:
    rows = orders_with_tag(session, tag)
    assert rows, f"no seeded order with tag {tag!r}"
    return rows[0]
