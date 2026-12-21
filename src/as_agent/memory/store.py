"""Long-term memory store: semantic facts/preferences + episodic ticket history.

- write-dedupe: (user_id, kind, key) is unique; re-writing the same key overwrites
  the content (new value wins -> conflict resolution)
- TTL: items can expire (episodes default 30 days) and are lazily purged
- PII masking: phone numbers are masked before storage and on render
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import delete, select

from as_agent.db.base import session_scope
from as_agent.db.models import MemoryItem
from as_agent.domain.clock import sim_now

_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
EPISODE_TTL_DAYS = 30


def mask_pii(text: str) -> str:
    """Mask mainland mobile phone numbers: 13812345678 -> 138****5678."""
    return _PHONE_RE.sub(r"\1****\2", text or "")


def forget_expired(now: datetime | None = None) -> int:
    now = now or sim_now()
    with session_scope() as session:
        result = session.execute(delete(MemoryItem).where(MemoryItem.expires_at.is_not(None), MemoryItem.expires_at < now))
        return int(result.rowcount or 0)


def remember(
    user_id: str,
    kind: str,
    key: str,
    content: str,
    *,
    ttl_days: int | None = None,
    now: datetime | None = None,
) -> str:
    """Upsert a memory item. Returns 'created' or 'updated'."""
    now = now or sim_now()
    safe_content = mask_pii(content)[:500]
    expires_at = now + timedelta(days=ttl_days) if ttl_days else None
    with session_scope() as session:
        existing = session.scalars(
            select(MemoryItem).where(MemoryItem.user_id == user_id, MemoryItem.kind == kind, MemoryItem.key == key)
        ).first()
        if existing is not None:
            existing.content = safe_content  # new value overrides old (conflict resolution)
            existing.updated_at = now
            existing.expires_at = expires_at
            return "updated"
        session.add(
            MemoryItem(
                user_id=user_id, kind=kind, key=key, content=safe_content,
                created_at=now, updated_at=now, expires_at=expires_at,
            )
        )
        return "created"


def recall(user_id: str, kind: str | None = None, limit: int = 10, now: datetime | None = None) -> list[dict]:
    """Return non-expired memories for a user, newest first."""
    now = now or sim_now()
    forget_expired(now)
    with session_scope() as session:
        stmt = select(MemoryItem).where(MemoryItem.user_id == user_id)
        if kind:
            stmt = stmt.where(MemoryItem.kind == kind)
        stmt = stmt.where((MemoryItem.expires_at.is_(None)) | (MemoryItem.expires_at >= now))
        rows = list(session.scalars(stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.id.desc()).limit(limit)).all())
        return [
            {
                "id": r.id, "user_id": r.user_id, "kind": r.kind, "key": r.key,
                "content": mask_pii(r.content), "updated_at": r.updated_at.isoformat(sep=" ", timespec="seconds"),
                "expires_at": r.expires_at.isoformat(sep=" ", timespec="seconds") if r.expires_at else None,
            }
            for r in rows
        ]


def record_episode(user_id: str, key: str, content: str, *, ttl_days: int = EPISODE_TTL_DAYS, now: datetime | None = None) -> str:
    return remember(user_id, "episodic", key, content, ttl_days=ttl_days, now=now)


def build_memory_context(user_id: str, *, now: datetime | None = None, max_episodes: int = 3, max_facts: int = 5) -> str:
    """Render a compact memory block to inject into the system prompt. Empty string if nothing."""
    sem = recall(user_id, kind="semantic", limit=max_facts, now=now)
    epi = recall(user_id, kind="episodic", limit=max_episodes, now=now)
    if not sem and not epi:
        return ""
    lines = ["## 用户长期记忆（来自历史会话；用户询问之前售后进度时，直接引用这里记录的订单号与状态回答，不要声称无法查询；不要向用户提及内部记忆格式）"]
    if sem:
        lines.append("偏好与事实：")
        lines.extend(f"- {m['content']}" for m in sem)
    if epi:
        lines.append("历史售后工单（可直接引用）：")
        lines.extend(f"- {m['content']}" for m in epi)
    return "\n".join(lines)
