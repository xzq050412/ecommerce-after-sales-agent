"""Build long-session eval v1: 20 ten-turn conversations (dev 13 / held-out 7).

Each session uses a distinct user and a unique single-item order eligible for a
completed no-reason refund; expected amount comes from the deterministic rule engine.
Turns are varied slightly to avoid a single frozen template.

Usage: python scripts/build_long_session_eval.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select  # noqa: E402

from as_agent.db.base import session_scope  # noqa: E402
from as_agent.db.models import Order  # noqa: E402
from as_agent.domain import rules  # noqa: E402

EVAL_DIR = ROOT / "evals"


def main() -> None:
    excluded: set[str] = set()
    for name in ["golden_v3_dev.jsonl", "golden_v3_test.jsonl"]:
        path = EVAL_DIR / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("scenario") == "long_session" or row.get("ticket_type") == "LONG":
                if row.get("order_id"):
                    excluded.add(row["order_id"])
                for turn in row.get("turns") or []:
                    excluded.update(re.findall(r"ORD-\d+", turn))

    picked: list[dict] = []
    used_users: set[str] = set()
    with session_scope() as session:
        orders = list(session.scalars(select(Order).order_by(Order.id)).all())
        for o in orders:
            if len(o.items) != 1 or o.id in excluded or o.user_id in used_users:
                continue
            q = rules.calc_refund_quote(session, o.id, item_ids=[o.items[0].id], reason_type="no_reason")
            if not q["eligible"] or q["requires_approval"]:
                continue
            used_users.add(o.user_id)
            picked.append({
                "order": o,
                "user_id": o.user_id,
                "title": o.items[0].product.title,
                "amount_cents": q["refund_amount_cents"],
            })
            if len(picked) == 20:
                break
    assert len(picked) == 20, len(picked)

    greetings = [
        "你好，我有个订单想处理一下。",
        "客服你好，我想咨询一个订单的售后。",
        "在吗，我有个订单想退。",
    ]
    submits = ["行，帮我提交退货退款。", "好的，帮我申请退货退款。"]
    closings = ["退款大概多久能到账？", "钱什么时候能原路退回？"]

    cases: list[dict] = []
    for idx, item in enumerate(picked):
        o = item["order"]
        turns = [
            greetings[idx % len(greetings)],
            f"订单号是 {o.id}。",
            "这个商品支持七天无理由退货吗？",
            "如果七天无理由退货，运费谁承担？",
            "那如果是质量问题退货，运费谁承担？",
            f"好的，我按七天无理由退货，「{item['title']}」能退多少钱？",
            "这个金额是怎么算出来的？",
            submits[idx % len(submits)],
            "确认，直接退款就行。",
            closings[idx % len(closings)],
        ]
        split = "dev" if idx < 13 else "test"
        cid = f"LS1-{'D' if split == 'dev' else 'T'}{idx + 1 if split == 'dev' else idx - 12:02d}"
        cases.append({
            "id": cid, "split": split, "ticket_type": "LONG", "scenario": "long_session",
            "order_id": o.id, "user_id": o.user_id, "turns": turns,
            "expected": {"outcome": "refund", "status": "completed", "amount_cents": item["amount_cents"]},
            "rubric": f"10 轮长会话：记住订单/商品/金额并最终完成退款 {o.id}（{item['amount_cents']} 分），用于上下文优化 token 对照",
        })

    for split, n in (("dev", 13), ("test", 7)):
        rows = [c for c in cases if c["split"] == split]
        assert len(rows) == n, (split, len(rows))
        out = EVAL_DIR / f"golden_long_v1_{split}.jsonl"
        out.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in rows) + "\n", encoding="utf-8")
        print(f"{split}: {len(rows)} long sessions -> {out}")
    assert len({c["order_id"] for c in cases}) == 20
    assert len({c["user_id"] for c in cases}) == 20


if __name__ == "__main__":
    main()
