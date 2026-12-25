"""Rule-based extraction of durable user preferences from a user message.

Stores short, structured preferences in the semantic layer (memory_items kind="semantic"):
- nickname          (称呼)
- tone              (回复风格)
- preferred_carrier (偏好物流)

Preference writes go through memory_store.remember(), so same-key overwrite (new wins),
PII masking and TTL are shared with the rest of the memory store.
"""

from __future__ import annotations

import re
from datetime import datetime

from as_agent.domain.clock import sim_now
from as_agent.memory import store as memory_store

PREFERENCE_TTL_DAYS = 180

_NICKNAME_RE = re.compile(
    r"(?:以后|今后|之后|往后)?\s*(?:请)?(?:可以)?(?<!别)(?<!不要)(?<!不用)(?:叫我|称呼我|喊我)(?:为|做)?\s*([A-Za-z0-9\u4e00-\u9fa5]{1,8})"
)
_NICK_SUFFIXES = ("就可以", "就行", "就好", "即可", "好吗", "可以吗", "吧", "啦", "呀", "哦")

_CARRIER_RE = re.compile(
    r"(?:以后|今后|之后|默认|优先|尽量|只用|偏好|喜欢用|请用|都发)\s*(?:都)?\s*(?:用|走|发|选)?\s*"
    r"(顺丰|京东物流|京东|中通|圆通|申通|韵达|极兔|邮政|EMS|菜鸟)"
)
_TONE_RULES = (
    (("简洁", "简短", "别啰嗦", "少说废话", "直接点", "直接说"), "简洁直接"),
    (("详细", "耐心", "细致", "具体一点", "说清楚"), "详细耐心"),
    (("亲切", "温柔", "热情"), "亲切热情"),
)


def _clean_nickname(raw: str) -> str:
    value = raw.strip()
    changed = True
    while changed and value:
        changed = False
        for suffix in _NICK_SUFFIXES:
            if value.endswith(suffix) and len(value) > len(suffix):
                value = value[: -len(suffix)]
                changed = True
    return value[:8]


def extract_preferences(text: str) -> list[dict[str, str]]:
    """Extract explicit durable preferences from one user message."""
    text = text or ""
    prefs: list[dict[str, str]] = []

    nick = _NICKNAME_RE.search(text)
    if nick:
        name = _clean_nickname(nick.group(1))
        if name:
            prefs.append({"key": "nickname", "content": f"用户希望被称呼为：{name}"})

    tones = [label for keywords, label in _TONE_RULES if any(k in text for k in keywords)]
    if tones:
        # de-duplicate while keeping order
        tones = list(dict.fromkeys(tones))
        prefs.append({"key": "tone", "content": "用户偏好回复风格：" + "、".join(tones)})

    carrier = _CARRIER_RE.search(text)
    if carrier:
        prefs.append({"key": "preferred_carrier", "content": f"用户偏好物流：{carrier.group(1)}"})

    return prefs


def store_preferences(user_id: str, text: str, *, now: datetime | None = None) -> int:
    """Extract and upsert preferences. Returns number of preference items created/updated."""
    if not user_id:
        return 0
    prefs = extract_preferences(text)
    if not prefs:
        return 0
    now = now or sim_now()
    existing = {m["key"]: m["content"] for m in memory_store.recall(user_id, kind="semantic", limit=100, now=now)}
    written = 0
    for pref in prefs:
        safe_content = memory_store.mask_pii(pref["content"])[:500]
        if existing.get(pref["key"]) == safe_content:
            continue
        memory_store.remember(
            user_id, "semantic", pref["key"], pref["content"], ttl_days=PREFERENCE_TTL_DAYS, now=now
        )
        written += 1
    return written
