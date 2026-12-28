import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    return [json.loads(line) for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_multi_intent_v2_structure_and_actions():
    dev = _load("multi_intent_v2_dev.jsonl")
    test = _load("multi_intent_v2_test.jsonl")
    assert len(dev) == 12 and len(test) == 8
    rows = dev + test
    assert len({r["id"] for r in rows}) == 20
    assert all(r["split"] == "dev" for r in dev) and all(r["split"] == "test" for r in test)
    scenarios = {r["scenario"] for r in rows}
    for needed in {
        "multi_two_refunds", "multi_two_refunds_pending", "multi_refund_pp",
        "multi_refund_lost", "multi_refund_delivery_failed", "multi_refund_courier_pickup",
        "multi_refund_courier_transit", "multi_exchange_pp", "multi_exchange_lost",
        "multi_pp_invoice", "multi_refund_faq", "multi_three_intents", "multi_three_intents_faq",
    }:
        assert needed in scenarios, needed

    all_orders: list[str] = []
    for r in rows:
        exp = r["expected"]
        assert exp["outcome"] == "composite", r["id"]
        actions = exp["actions"]
        is_faq_combo = r["scenario"] in {"multi_refund_faq", "multi_three_intents_faq"}
        assert (1 if r["scenario"] == "multi_refund_faq" else 2) <= len(actions) <= 3, r["id"]
        if not is_faq_combo:
            assert len(actions) >= 2, r["id"]
        order_ids = []
        for act in actions:
            if act.get("order_id"):
                order_ids.append(act["order_id"])
            if act["outcome"] in {"refund", "price_protection"}:
                assert isinstance(act["amount_cents"], int), (r["id"], act)
        assert len(order_ids) == len(set(order_ids)), r["id"]
        mentioned = set(re.findall(r"ORD-\d+", r["turns"][0]))
        assert set(order_ids) <= mentioned | {None}, r["id"]
        if r["scenario"] in {"multi_refund_faq", "multi_three_intents_faq"}:
            assert exp.get("answer_any") and exp.get("cite_any"), r["id"]
        all_orders.extend(mentioned)

    # every order is used once across both splits, and none was used by multi_intent_v1
    assert len(all_orders) == len(set(all_orders)), "orders reused inside multi_intent_v2"
    v1_orders = set()
    for line in (ROOT / "evals" / "multi_intent_v1.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            v1_orders.update(re.findall(r"ORD-\d+", line))
    assert not (set(all_orders) & v1_orders)


def test_multi_intent_v2_has_three_intent_cases_in_both_splits():
    dev = _load("multi_intent_v2_dev.jsonl")
    test = _load("multi_intent_v2_test.jsonl")
    assert any(len(r["expected"]["actions"]) == 3 for r in dev)
    faq3 = [r for r in test if r["scenario"] == "multi_three_intents_faq"]
    assert faq3 and len(faq3[0]["expected"]["actions"]) == 2 and faq3[0]["expected"].get("cite_any")
