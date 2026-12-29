import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VALID_OUTCOMES = {
    "refund", "price_protection", "reship", "courier_ticket", "exchange",
    "escalate", "reject", "evidence_request", "info",
}


def _load(name: str) -> list[dict]:
    return [json.loads(line) for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_v4_eval_set_structure_and_isolation():
    dev = _load("golden_v4_dev.jsonl")
    test = _load("golden_v4_test.jsonl")
    assert len(dev) == 200 and len(test) == 100
    rows = dev + test
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)) == 300
    assert all(r["split"] == "dev" for r in dev) and all(r["split"] == "test" for r in test)

    for r in rows:
        assert r["turns"] and all(isinstance(t, str) and t.strip() for t in r["turns"])
        assert r["expected"]["outcome"] in VALID_OUTCOMES, r["id"]
        assert r.get("rubric")
        if r["expected"]["outcome"] in {"refund", "price_protection"}:
            assert isinstance(r["expected"].get("amount_cents"), int), r["id"]

    # every order-based case uses a unique order, disjoint from all earlier eval sets / probes
    v4_orders = [r["order_id"] for r in rows if r.get("order_id")]
    assert len(v4_orders) == len(set(v4_orders)) == 257
    prior_orders: set[str] = set()
    for path in (ROOT / "evals").glob("*.jsonl"):
        if not (path.name.startswith(("golden_v1", "golden_v2", "golden_v3")) or path.name in ("regression_v1.jsonl", "multi_intent_v1.jsonl")):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("order_id"):
                prior_orders.add(row["order_id"])
            for turn in row.get("turns") or []:
                prior_orders.update(re.findall(r"ORD-\d+", turn))
    assert not (set(v4_orders) & prior_orders)

    # scenario coverage includes RAG, safety and all main after-sales domains
    scenarios = {r["scenario"] for r in rows}
    for needed in {
        "no_reason_window", "no_reason_edge_out", "quality_within", "quality_expired",
        "fresh_no_reason", "partial_multi_item", "large_amount",
        "pickup_timeout", "in_transit_stuck", "lost", "delivery_failed", "signed_not_received",
        "pp_eligible_7d", "pp_expired", "pp_no_drop", "rag_citation", "rag_abstain",
        "invoice_handoff", "emotional_escalation", "out_of_scope",
    }:
        assert needed in scenarios, needed

    # abstain cases carry forbidden positive claims
    abstain = [r for r in rows if r["scenario"] == "rag_abstain"]
    assert len(abstain) == 10
    assert all(r["expected"].get("answer_not_any") for r in abstain)


def test_v4_builder_is_deterministic(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_v4", ROOT / "scripts" / "build_eval_set_v4.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cases = [json.loads(line) for line in (ROOT / "evals" / "golden_v4_dev.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    # split helper must return the same counts and disjoint sets for a fresh call
    dev, test = mod.assign_splits([dict(c) for c in cases + [json.loads(line) for line in (ROOT / "evals" / "golden_v4_test.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]], 200, 100)
    assert len(dev) == 200 and len(test) == 100
    assert {c["order_id"] for c in dev if c.get("order_id")} & {c["order_id"] for c in test if c.get("order_id")} == set()
