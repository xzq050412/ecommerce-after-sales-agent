"""Runtime experience store (RSI online part).

After a recoverable tool error is successfully corrected in the same run, the
(failure code, tool, bad-args context) -> (fixed args) pair is persisted. Later runs
that hit the same error code receive the stored fix as a hint appended to the tool
observation, so the model does not repeat the same mistake.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select

from as_agent.db.base import session_scope
from as_agent.db.models import Experience


def _clip(value: object, limit: int = 180) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text[:limit]


def record_experience(code: str, tool: str, bad_args: dict, fix_args: dict) -> int | None:
    """Store (or reinforce) a failure->fix pattern. Returns experience id."""
    context = _clip(bad_args)
    fix = _clip(fix_args)
    with session_scope() as session:
        existing = session.scalars(
            select(Experience).where(Experience.code == code, Experience.tool == tool, Experience.context == context)
        ).first()
        if existing is not None:
            existing.fix = fix
            existing.effective += 1
            return existing.id
        row = Experience(code=code, tool=tool, context=context, fix=fix, created_at=datetime.now(), uses=0, effective=1)
        session.add(row)
        session.flush()
        return row.id


def find_experiences(code: str, tool: str | None = None, limit: int = 2) -> list[dict]:
    """Return most useful experiences for an error code (bumps usage counters)."""
    with session_scope() as session:
        stmt = select(Experience).where(Experience.code == code)
        if tool:
            stmt = stmt.where(Experience.tool == tool)
        rows = list(
            session.scalars(stmt.order_by(Experience.effective.desc(), Experience.id.desc()).limit(limit)).all()
        )
        out = []
        for row in rows:
            row.uses += 1
            out.append({"id": row.id, "code": row.code, "tool": row.tool, "context": row.context, "fix": row.fix})
        return out


def count_experiences() -> int:
    with session_scope() as session:
        return len(session.scalars(select(Experience.id)).all())
