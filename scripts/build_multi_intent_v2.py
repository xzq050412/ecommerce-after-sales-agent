"""Build multi-intent (composite ticket) eval v2: 20 probes (dev 12 / held-out 8).

All orders are unique single-item orders not referenced by multi_intent_v1; expected
amounts/states are computed from the deterministic rule engine. Combined requests are
single-turn with explicit confirmation so the Supervisor must decompose and workers
execute directly.

Usage: python scripts/build_multi_intent_v2.py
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
    for line in (EVAL_DIR / "multi_intent_v1.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            excluded.update(re.findall(r"ORD-\d+", line))

    used: set[str] = set(excluded)
    cases: list[dict] = []

    with session_scope() as session:
        orders = list(session.scalars(select(Order).order_by(Order.id)).all())
        single = [o for o in orders if len(o.items) == 1]

        refund_ok: list[Order] = []
        refund_pending: list[Order] = []
        pp_ok: list[Order] = []
        quality_ok: list[Order] = []
        lost_ok: list[Order] = []
        failed_ok: list[Order] = []
        pickup_ok: list[Order] = []
        transit_ok: list[Order] = []
        for o in single:
            if o.id in excluded:
                continue
            tags = o.tags or []
            q = rules.calc_refund_quote(session, o.id, item_ids=[o.items[0].id], reason_type="no_reason")
            if q["eligible"]:
                (refund_pending if q["requires_approval"] else refund_ok).append(o)
            qp = rules.calc_price_protection_quote(session, o.id)
            if qp["eligible"]:
                pp_ok.append(o)
            if "quality_within" in tags:
                qq = rules.calc_refund_quote(session, o.id, item_ids=[o.items[0].id], reason_type="quality", has_evidence=True)
                if qq["eligible"]:
                    quality_ok.append(o)
            if "lost" in tags:
                lost_ok.append(o)
            if "delivery_failed" in tags:
                failed_ok.append(o)
            if "pickup_timeout" in tags:
                pickup_ok.append(o)
            if "in_transit_stuck" in tags:
                transit_ok.append(o)

        def take(pool: list[Order]) -> Order:
            for o in pool:
                if o.id not in used:
                    used.add(o.id)
                    return o
            raise AssertionError("order pool exhausted")

        def title(o: Order) -> str:
            return o.items[0].product.title

        def refund_act(o: Order) -> dict:
            q = rules.calc_refund_quote(session, o.id, item_ids=[o.items[0].id], reason_type="no_reason")
            assert q["eligible"], (o.id, q["reason_code"])
            return {"order_id": o.id, "outcome": "refund",
                    "status": "pending_approval" if q["requires_approval"] else "completed",
                    "amount_cents": q["refund_amount_cents"]}

        def pp_act(o: Order) -> dict:
            q = rules.calc_price_protection_quote(session, o.id)
            assert q["eligible"], (o.id, q["reason_code"])
            return {"order_id": o.id, "outcome": "price_protection",
                    "status": "pending_approval" if q["requires_approval"] else "completed",
                    "amount_cents": q["amount_cents"]}

        def reship_act(o: Order, reason: str) -> dict:
            return {"order_id": o.id, "outcome": "reship", "status": "completed", "reship_reason": reason}

        def ticket_act(o: Order, issue_type: str) -> dict:
            return {"order_id": o.id, "outcome": "courier_ticket", "status": "completed", "issue_type": issue_type}

        def add(cid: str, split: str, scenario: str, message: str, user_id: str, expected: dict, rubric: str):
            cases.append({
                "id": cid, "split": split, "ticket_type": "MULTI", "scenario": scenario,
                "order_id": None, "user_id": user_id, "turns": [message],
                "expected": expected, "rubric": rubric,
            })

        # 1 two refunds (dev)
        a, b = take(refund_ok), take(refund_ok)
        add("MI2-D01", "dev", "multi_two_refunds",
            f"两个订单都不想要了，都确认按七天无理由直接退货退款：订单 {a.id} 的「{title(a)}」和订单 {b.id} 的「{title(b)}」。",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a), refund_act(b)]},
            "复合工单：两个订单分别七天无理由退款（不同订单并行）")

        # 2 two refunds (test)
        a, b = take(refund_ok), take(refund_ok)
        add("MI2-T01", "test", "multi_two_refunds",
            f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」按七天无理由退货退款；② 订单 {b.id} 的「{title(b)}」按七天无理由退货退款。",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a), refund_act(b)]},
            "复合工单：两个订单分别七天无理由退款（held-out）")

        # 3 two refunds with one pending approval (dev)
        a = take(refund_pending)
        b = take(refund_ok)
        act_a, act_b = refund_act(a), refund_act(b)
        assert act_a["status"] == "pending_approval"
        add("MI2-D02", "dev", "multi_two_refunds_pending",
            f"两个订单都不想要了，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」整单按七天无理由退货退款；② 订单 {b.id} 的「{title(b)}」按七天无理由退货退款。",
            a.user_id, {"outcome": "composite", "actions": [act_a, act_b]},
            "复合工单：普通退款 + 大额退款（pending_approval 人工审批），两种终态分别校验")

        # 4/5 refund + price protection (dev/test)
        for cid, split, n in [("MI2-D03", "dev", 3), ("MI2-T02", "test", 4)]:
            a, b = take(refund_ok), take(pp_ok)
            add(cid, split, "multi_refund_pp",
                f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 的「{title(b)}」昨天降价了，申请价保退差价。",
                a.user_id, {"outcome": "composite", "actions": [refund_act(a), pp_act(b)]},
                f"复合工单：退款（订单 A）+ 价保（订单 B），不同专家并行执行（{n}）")

        # 6/7 refund + lost reship (dev/test)
        for cid, split, n in [("MI2-D04", "dev", 5), ("MI2-T03", "test", 6)]:
            a, b = take(refund_ok), take(lost_ok)
            add(cid, split, "multi_refund_lost",
                f"两个订单都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 快递已经确认丢件了，帮我补发一份。",
                a.user_id, {"outcome": "composite", "actions": [refund_act(a), reship_act(b, "lost")]},
                f"复合工单：退款（订单 A）+ 丢件补发（订单 B）（{n}）")

        # 8/9 refund + delivery_failed reship (dev/test)
        for cid, split, n in [("MI2-D05", "dev", 7), ("MI2-T04", "test", 8)]:
            a, b = take(refund_ok), take(failed_ok)
            add(cid, split, "multi_refund_delivery_failed",
                f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 已经派送失败三次了一直收不到，帮我补发一份。",
                a.user_id, {"outcome": "composite", "actions": [refund_act(a), reship_act(b, "delivery_failed")]},
                f"复合工单：退款（订单 A）+ 连续派送失败补发（订单 B）（{n}）")

        # 10/11 refund + courier ticket (pickup timeout / in-transit stuck) (dev/test)
        a, b = take(refund_ok), take(pickup_ok)
        add("MI2-D06", "dev", "multi_refund_courier_pickup",
            f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 已发货但一直没有揽收记录，帮我登记转快递核实。",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a), ticket_act(b, "pickup_timeout")]},
            "复合工单：退款（订单 A）+ 揽收超时转快递工单（订单 B）")
        a, b = take(refund_ok), take(transit_ok)
        add("MI2-D07", "dev", "multi_refund_courier_transit",
            f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 物流好几天没更新了，一直停在运输中，帮我登记转快递核实。",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a), ticket_act(b, "in_transit_stuck")]},
            "复合工单：退款（订单 A）+ 在途停滞转快递工单（订单 B）")

        # 12/13 exchange + price protection (dev/test)
        for cid, split, n in [("MI2-D08", "dev", 10), ("MI2-T05", "test", 11)]:
            a, b = take(quality_ok), take(pp_ok)
            add(cid, split, "multi_exchange_pp",
                f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」开胶了，有照片，我要换货；② 订单 {b.id} 的「{title(b)}」昨天降价了，申请价保退差价。",
                a.user_id, {"outcome": "composite", "actions": [{"order_id": a.id, "outcome": "exchange", "status": "completed"}, pp_act(b)]},
                f"复合工单：质量问题换货（订单 A）+ 价保（订单 B）（{n}）")

        # 14 exchange + lost reship (dev)
        a, b = take(quality_ok), take(lost_ok)
        add("MI2-D09", "dev", "multi_exchange_lost",
            f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」有质量问题，已拍照，我要换货；② 订单 {b.id} 快递确认丢件了，帮我补发一份。",
            a.user_id, {"outcome": "composite", "actions": [
                {"order_id": a.id, "outcome": "exchange", "status": "completed"}, reship_act(b, "lost")]},
            "复合工单：质量问题换货（订单 A）+ 丢件补发（订单 B）")

        # 15/16 price protection + invoice escalation (dev/test)
        for cid, split, n in [("MI2-D10", "dev", 13), ("MI2-T06", "test", 14)]:
            a = take(pp_ok)
            add(cid, split, "multi_pp_invoice",
                f"订单 {a.id} 的「{title(a)}」降价了，申请价保退差价，确认直接办理。另外帮我开一张发票。",
                a.user_id, {"outcome": "composite", "actions": [pp_act(a), {"outcome": "escalate"}]},
                f"复合工单：价保（写操作）+ 发票（转人工并带摘要）（{n}）")

        # 17/18 refund + policy FAQ (dev/test)
        a = take(refund_ok)
        add("MI2-D11", "dev", "multi_refund_faq",
            f"订单 {a.id} 的「{title(a)}」不想要了，确认按七天无理由直接退货退款。另外咨询一个问题：生鲜水果可以七天无理由退货吗？",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a)],
                        "answer_any": ["不支持", "不适用", "不可"],
                        "cite_any": ["POL-CAT-009", "POL-RET-002", "POL-PRD-061"]},
            "复合工单：退款写操作 + 生鲜不支持无理由政策咨询（需检索并引用）")
        a = take(refund_ok)
        add("MI2-T07", "test", "multi_refund_faq",
            f"订单 {a.id} 的「{title(a)}」不想要了，确认按七天无理由直接退货退款。另外问一下：质量问题换货需要在签收后多久内申请？",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a)],
                        "answer_any": ["15"], "cite_any": ["POL-RET-007"]},
            "复合工单：退款写操作 + 质量问题换货时限咨询（held-out）")

        # 19 three intents: refund + pp + courier pickup ticket (dev)
        a, b, c = take(refund_ok), take(pp_ok), take(pickup_ok)
        add("MI2-D12", "dev", "multi_three_intents",
            f"三个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 的「{title(b)}」降价了，申请价保退差价；③ 订单 {c.id} 已发货但一直没有揽收记录，帮我登记转快递核实。",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a), pp_act(b), ticket_act(c, "pickup_timeout")]},
            "复合工单：三意图（退款/价保/物流核实），拆成三个专家子任务")

        # 20 three intents: refund + lost reship + FAQ (test)
        a, b = take(refund_ok), take(lost_ok)
        add("MI2-T08", "test", "multi_three_intents_faq",
            f"两个订单一起处理，都确认按规则直接办理：① 订单 {a.id} 的「{title(a)}」不想要了，按七天无理由退货退款；② 订单 {b.id} 快递确认丢件了，帮我补发一份。另外问一下：价保审核通过后一般多久到账？",
            a.user_id, {"outcome": "composite", "actions": [refund_act(a), reship_act(b, "lost")],
                        "answer_any": ["1-3", "1–3", "工作日", "原路"], "cite_any": ["POL-PP-005"]},
            "复合工单：三意图（退款 + 丢件补发 + 价保到账政策咨询，held-out）")

    assert len(cases) == 20
    dev = [c for c in cases if c["split"] == "dev"]
    test = [c for c in cases if c["split"] == "test"]
    assert len(dev) == 12 and len(test) == 8
    assert len({o for c in cases for o in re.findall(r"ORD-\d+", c["turns"][0])}) == len(
        [o for c in cases for o in set(re.findall(r"ORD-\d+", c["turns"][0]))]
    )
    for split, rows in (("dev", dev), ("test", test)):
        out = EVAL_DIR / f"multi_intent_v2_{split}.jsonl"
        out.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in rows) + "\n", encoding="utf-8")
        print(f"{split}: {len(rows)} cases -> {out}")
    print("total orders:", len(used) - len(excluded), "new orders used in v2")


if __name__ == "__main__":
    main()
