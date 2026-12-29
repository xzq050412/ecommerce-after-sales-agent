import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    return [json.loads(line) for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_long_session_eval_structure():
    dev = _load("golden_long_v1_dev.jsonl")
    test = _load("golden_long_v1_test.jsonl")
    assert len(dev) == 13 and len(test) == 7
    rows = dev + test
    assert len({r["id"] for r in rows}) == 20
    assert all(r["split"] == "dev" for r in dev) and all(r["split"] == "test" for r in test)
    assert len({r["order_id"] for r in rows}) == 20
    assert len({r["user_id"] for r in rows}) == 20
    for r in rows:
        assert r["ticket_type"] == "LONG"
        assert len(r["turns"]) == 10
        assert r["expected"]["outcome"] == "refund"
        assert r["expected"]["status"] == "completed"
        assert isinstance(r["expected"]["amount_cents"], int)
        assert r["order_id"] in r["turns"][1]
        assert r["turns"][8] == "确认，直接退款就行。"

    # no overlap with existing v3 long-session orders
    v3_long_orders = set()
    for name in ("golden_v3_dev.jsonl", "golden_v3_test.jsonl"):
        for r in _load(name):
            if r.get("scenario") == "long_session" and r.get("order_id"):
                v3_long_orders.add(r["order_id"])
    assert not ({r["order_id"] for r in rows} & v3_long_orders)
