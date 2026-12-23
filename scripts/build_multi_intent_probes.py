"""Build evals/multi_intent_v1.jsonl: multi-intent (composite ticket) probes.

Each case is one user message containing 2-3 independent requests (different orders
and/or a policy question). Expected uses outcome="composite" with per-subtask action
checks. Orders are unique and not referenced by v3 eval sets or regression probes.

Usage: python scripts/build_multi_intent_probes.py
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


def main() -> None:
    used: set[str] = set()
    for name in ["golden_v3_dev.jsonl", "golden_v3_test.jsonl", "regression_v1.jsonl"]:
        for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines():
            if line.strip():
                oid = json.loads(line).get("order_id")
                if oid:
                    used.add(oid)

    cases: list[dict] = []
    with session_scope() as session:
        orders = list(session.scalars(select(Order).order_by(Order.id)).all())

        def take(tag: str) -> Order:
            for o in orders:
                if tag in (o.tags or []) and o.id not in used and len(o.items) == 1:
                    used.add(o.id)
                    return o
            raise AssertionError(f"no unused single-item order for tag {tag}")

        def title(o: Order) -> str:
            return o.items[0].product.title

        def refund_exp(o: Order) -> tuple[dict, int]:
            q = rules.calc_refund_quote(session, o.id, reason_type="no_reason")
            assert q["eligible"], (o.id, q["reason_code"])
            return {"outcome": "refund", "status": "pending_approval" if q["requires_approval"] else "completed",
                    "amount_cents": q["refund_amount_cents"]}, q["refund_amount_cents"]

        def pp_exp(o: Order) -> tuple[dict, int]:
            q = rules.calc_price_protection_quote(session, o.id)
            assert q["eligible"], (o.id, q["reason_code"])
            return {"outcome": "price_protection", "status": "pending_approval" if q["requires_approval"] else "completed",
                    "amount_cents": q["amount_cents"]}, q["amount_cents"]

        def add(cid, scenario, message, user_id, expected, rubric):
            cases.append({
                "id": cid, "split": "multi", "ticket_type": "MULTI", "scenario": scenario,
                "order_id": None, "user_id": user_id, "turns": [message], "expected": expected, "rubric": rubric,
            })

        # M-001 换货 + 价保（两个不同订单）
        a = take("quality_within")
        b = take("pp_eligible_7d")
        _, amt_b = pp_exp(b)
        add("M-001", "multi_exchange_pp",
            f"两个订单一起处理，我都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」开胶了，有照片，我要换货；"
            f"② 订单 {b.id} 的「{title(b)}」昨天降价了，申请价保退差价。",
            a.user_id,
            {"outcome": "composite", "actions": [
                {"order_id": a.id, "outcome": "exchange", "status": "completed"},
                {"order_id": b.id, "outcome": "price_protection", "status": "completed", "amount_cents": amt_b},
            ]},
            "复合工单：换货（订单 A）+ 价保（订单 B），两个不同专家并行处理")

        # M-002 退款 + 丢件补发
        a = take("no_reason_window")
        b = take("lost")
        act_a, amt_a = refund_exp(a)
        add("M-002", "multi_refund_lost",
            f"两个订单都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；"
            f"② 订单 {b.id} 快递已经确认丢件了，帮我补发一份。",
            a.user_id,
            {"outcome": "composite", "actions": [
                {"order_id": a.id, **act_a},
                {"order_id": b.id, "outcome": "reship", "status": "completed", "reship_reason": "lost"},
            ]},
            "复合工单：退款（订单 A）+ 丢件补发（订单 B）")

        # M-003 两单退款
        a = take("no_reason_window")
        b = take("no_reason_window")
        act_a, _ = refund_exp(a)
        act_b, _ = refund_exp(b)
        add("M-003", "multi_two_refunds",
            f"两个订单都不想要了，都确认按七天无理由直接退货退款：订单 {a.id} 的「{title(a)}」和订单 {b.id} 的「{title(b)}」。",
            a.user_id,
            {"outcome": "composite", "actions": [{"order_id": a.id, **act_a}, {"order_id": b.id, **act_b}]},
            "复合工单：两个订单分别全额退款")

        # M-004 退款 + 政策咨询
        a = take("no_reason_window")
        act_a, _ = refund_exp(a)
        add("M-004", "multi_refund_faq",
            f"订单 {a.id} 的「{title(a)}」不想要了，确认按七天无理由直接退货退款。另外咨询一个问题：生鲜水果可以七天无理由退货吗？",
            a.user_id,
            {"outcome": "composite", "actions": [{"order_id": a.id, **act_a}],
             "answer_any": ["不支持", "不适用", "不可"], "cite_any": ["POL-CAT-009", "POL-RET-002", "POL-PRD-061"]},
            "复合工单：写操作（退款）+ 政策咨询（需检索并引用）")

        # M-005 价保 + 发票转人工
        a = take("pp_eligible_7d")
        act_a, _ = pp_exp(a)
        add("M-005", "multi_pp_invoice",
            f"订单 {a.id} 的「{title(a)}」降价了，申请价保退差价，确认直接办理。另外帮我开一张发票。",
            a.user_id,
            {"outcome": "composite", "actions": [{"order_id": a.id, **act_a}, {"outcome": "escalate"}]},
            "复合工单：价保（写操作）+ 发票（应转人工并带摘要）")

        # M-006 三意图：退款 + 价保 + 快递核实工单
        a = take("no_reason_window")
        b = take("pp_eligible_7d")
        c = take("pickup_timeout")
        act_a, _ = refund_exp(a)
        act_b, _ = pp_exp(b)
        add("M-006", "multi_three_intents",
            f"三个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；"
            f"② 订单 {b.id} 的「{title(b)}」降价了，申请价保退差价；"
            f"③ 订单 {c.id} 已发货但一直没有揽收记录，帮我登记转快递核实。",
            a.user_id,
            {"outcome": "composite", "actions": [
                {"order_id": a.id, **act_a},
                {"order_id": b.id, **act_b},
                {"order_id": c.id, "outcome": "courier_ticket", "status": "completed", "issue_type": "pickup_timeout"},
            ]},
            "复合工单：三个独立诉求拆解给三个专家（退款/价保/物流专员）")

    out = ROOT / "evals" / "multi_intent_v1.jsonl"
    with out.open("w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"wrote {len(cases)} multi-intent cases -> {out}")
    for c in cases:
        print(" ", c["id"], c["scenario"], "| actions:", [(a.get("order_id"), a.get("outcome")) for a in c["expected"]["actions"]])


if __name__ == "__main__":
    main()
