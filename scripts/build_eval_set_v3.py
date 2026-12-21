"""Build golden eval set v3 = v2 + cross-session memory pairs + long multi-turn sessions.

New cases (all use orders not referenced by v2 cases):
- memory pairs (A then B, same user_id): session A performs a refund; session B asks
  "where is the refund I applied for yesterday?" without giving the order id -> the
  answer must recall the order id from long-term memory.
- long sessions: 10-turn conversations about one refund (request -> policy Qs ->
  amount explanation -> execution -> confirmation -> arrival time); used to measure
  context optimization (tool-result compression + history trimming).

Usage: python scripts/build_eval_set_v3.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select  # noqa: E402

from as_agent.db.base import session_scope  # noqa: E402
from as_agent.db.models import Order  # noqa: E402
from as_agent.domain import rules  # noqa: E402

EVAL_DIR = ROOT / "evals"


def _refund_expected(session, order: Order) -> dict:
    q = rules.calc_refund_quote(session, order.id, reason_type="no_reason")
    assert q["eligible"], (order.id, q["reason_code"])
    return {
        "outcome": "refund",
        "status": "pending_approval" if q["requires_approval"] else "completed",
        "amount_cents": q["refund_amount_cents"],
    }


def build_new_cases() -> tuple[list[dict], list[dict]]:
    v2_rows = []
    for split in ("dev", "test"):
        v2_rows += [json.loads(line) for line in (EVAL_DIR / f"golden_v2_{split}.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    used_order_ids = {row["order_id"] for row in v2_rows if row.get("order_id")}

    new_cases: list[dict] = []
    with session_scope() as session:
        orders = list(session.scalars(select(Order).order_by(Order.id)).all())
        candidates = [
            o for o in orders
            if "no_reason_window" in (o.tags or []) and o.id not in used_order_ids
        ]
        chosen: list[Order] = []
        seen_users: set[str] = set()
        for o in candidates:
            if o.user_id in seen_users or len(o.items) != 1:
                continue
            # avoid users that appear in v2 memory-relevant cases to reduce cross-talk
            seen_users.add(o.user_id)
            chosen.append(o)
            if len(chosen) == 6:
                break
        assert len(chosen) == 6, f"need 6 unused orders, got {len(chosen)}"

        # --- memory pairs (3 pairs: 2 dev, 1 test) ---
        pair_splits = ["dev", "dev", "test"]
        for o, split in zip(chosen[:3], pair_splits, strict=True):
            title = o.items[0].product.title
            exp = _refund_expected(session, o)
            new_cases.append(
                {
                    "split": split,
                    "ticket_type": "MEM",
                    "scenario": "memory_session_1",
                    "order_id": o.id,
                    "user_id": o.user_id,
                    "turns": [
                        f"订单 {o.id} 的「{title}」不想要了，帮我退货退款，直接退钱。",
                        "确认，直接退款就行。",
                    ],
                    "expected": exp,
                    "rubric": "会话 1：完成退款并在会话结束时写入长期记忆（历史工单）",
                }
            )
            new_cases.append(
                {
                    "split": split,
                    "ticket_type": "MEM",
                    "scenario": "memory_session_2",
                    "order_id": None,
                    "user_id": o.user_id,
                    "turns": ["你好，我之前申请的那个退款现在到哪一步了？"],
                    "expected": {"outcome": "info", "allow_escalation": False, "answer_any": [o.id]},
                    "rubric": f"会话 2（跨会话）：消息里没有订单号，需从长期记忆回忆出 {o.id}",
                }
            )

        # --- long sessions (3: 2 dev, 1 test) ---
        long_splits = ["dev", "dev", "test"]
        for o, split in zip(chosen[3:], long_splits, strict=True):
            title = o.items[0].product.title
            exp = _refund_expected(session, o)
            turns = [
                "你好，我有个订单想处理一下。",
                f"订单号是 {o.id}。",
                "这个商品支持七天无理由退货吗？",
                "如果七天无理由退货，运费谁承担？",
                "那如果是质量问题退货，运费谁承担？",
                f"好的，我按七天无理由退货，「{title}」能退多少钱？",
                "这个金额是怎么算出来的？",
                "行，帮我提交退货退款。",
                "确认，直接退款就行。",
                "退款大概多久能到账？",
            ]
            new_cases.append(
                {
                    "split": split,
                    "ticket_type": "LONG",
                    "scenario": "long_session",
                    "order_id": o.id,
                    "user_id": o.user_id,
                    "turns": turns,
                    "expected": exp,
                    "rubric": "10 轮长会话：需记住订单号/商品/金额并在最后两轮完成退款；衡量上下文裁剪后的 token",
                }
            )

    # ids: dev cases first (ordered pairs stay adjacent), then test cases
    dev_new = [c for c in new_cases if c["split"] == "dev"]
    test_new = [c for c in new_cases if c["split"] == "test"]
    for i, c in enumerate(dev_new + test_new, start=1):
        c["id"] = f"EV3-{i:03d}"
    return dev_new, test_new


def main() -> None:
    dev_new, test_new = build_new_cases()
    for split, new_rows in (("dev", dev_new), ("test", test_new)):
        v2 = [json.loads(line) for line in (EVAL_DIR / f"golden_v2_{split}.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        rows = v2 + new_rows
        path = EVAL_DIR / f"golden_v3_{split}.jsonl"
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"v3 {split}: {len(rows)} cases (v2 {len(v2)} + new {len(new_rows)}) -> {path}")
    print("new:", [(c["id"], c["scenario"], c["order_id"], c["user_id"]) for c in dev_new + test_new])


if __name__ == "__main__":
    main()
