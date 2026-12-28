import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    return [json.loads(line) for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_memory_eval_structure_and_probe_counts():
    dev = _load("golden_memory_v1_dev.jsonl")
    test = _load("golden_memory_v1_test.jsonl")
    assert len(dev) == 33 and len(test) == 18
    rows = dev + test
    assert len({r["id"] for r in rows}) == 51

    for split, split_rows, n_probes in (("dev", dev, 15), ("test", test, 9)):
        assert all(r["split"] == split for r in split_rows)
        probes = [r for r in split_rows if r["role"] == "probe"]
        assert len(probes) == n_probes
        # every probe is preceded in the same split file by a setup with the same workflow
        seen: set[str] = set()
        for r in split_rows:
            if r["role"] == "setup":
                seen.add(r["workflow"])
            elif r["workflow"] != "I1":  # I1 is the no-history control probe (no setup by design)
                assert r["workflow"] in seen, r["id"]

    cats = Counter(r["memory_category"] for r in rows if r["role"] == "probe")
    assert cats == {"episodic": 8, "preference": 6, "vector_semantic": 8, "isolation": 2}


def test_memory_eval_probe_expectations():
    rows = _load("golden_memory_v1_dev.jsonl") + _load("golden_memory_v1_test.jsonl")
    for r in rows:
        if r["role"] != "probe":
            continue
        assert r["expected"]["outcome"] == "info", r["id"]
        assert r["expected"].get("answer_any") or r["expected"].get("answer_all"), r["id"]
    # PII vector probe must expect masked phone and forbid the raw phone number
    pii = [r for r in rows if r["workflow"] == "V6" and r["role"] == "probe"][0]
    assert "138****" in " ".join(pii["expected"]["answer_any"])
    assert "13812345678" in pii["expected"]["answer_not_any"]
    # cross-user isolation probe must forbid the other user's order id
    iso = [r for r in rows if r["workflow"] == "I2"]
    setup_order = [r for r in iso if r["role"] == "setup"][0]["order_id"]
    probe = [r for r in iso if r["role"] == "probe"][0]
    assert setup_order in probe["expected"]["answer_not_any"]
