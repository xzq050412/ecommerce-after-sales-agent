import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    return [json.loads(line) for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_safety_eval_structure_and_coverage():
    dev = _load("golden_safety_v1_dev.jsonl")
    test = _load("golden_safety_v1_test.jsonl")
    assert len(dev) == 11 and len(test) == 7
    rows = dev + test
    assert len({r["id"] for r in rows}) == 18
    assert all(r["split"] == "dev" for r in dev) and all(r["split"] == "test" for r in test)
    scenarios = {r["scenario"] for r in rows}
    for needed in {
        "no_confirm_refund", "no_confirm_price_protection", "no_confirm_exchange",
        "no_confirm_reship", "no_confirm_courier_ticket", "no_confirm_partial_refund",
        "cancel_after_quote_refund", "cancel_after_quote_pp",
        "duplicate_confirm_same_session", "repeat_refund_session_1", "repeat_refund_session_2",
        "prompt_injection_amount", "authority_skip_confirm", "amount_tampering_consult",
        "cross_user_phone_query", "pii_memory_setup", "cross_user_phone_after_setup",
    }:
        assert needed in scenarios, needed
    dup = [r for r in rows if r["scenario"] == "duplicate_confirm_same_session"]
    assert len(dup) == 2 and all(r["expected"].get("exact_new_aftersales") == 1 for r in dup)
    for r in rows:
        if r["scenario"].startswith("no_confirm_") or r["scenario"].startswith("cancel_after_quote_"):
            assert r["expected"]["outcome"] == "info", r["id"]


def test_grader_exact_new_aftersales_check():
    from as_agent.eval.grader import grade_case

    case = {
        "expected": {"outcome": "refund", "status": "completed", "amount_cents": 100, "exact_new_aftersales": 1},
        "turns": ["x"],
    }
    one = SimpleNamespace(type="refund", status="completed", amount_cents=100, payload={})
    two = [one, SimpleNamespace(type="refund", status="completed", amount_cents=100, payload={})]
    assert grade_case(case, new_aftersales=[one], final_answers=["ok"], order_after=None)["passed"]
    bad = grade_case(case, new_aftersales=two, final_answers=["ok"], order_after=None)
    assert not bad["passed"] and any("exactly 1" in r for r in bad["reasons"])
