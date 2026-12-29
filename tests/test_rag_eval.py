import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    return [json.loads(line) for line in (ROOT / "evals" / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_rag_eval_structure_and_categories():
    dev = _load("golden_rag_v1_dev.jsonl")
    test = _load("golden_rag_v1_test.jsonl")
    assert len(dev) == 32 and len(test) == 16
    rows = dev + test
    assert len({r["id"] for r in rows}) == 48
    assert all(r["split"] == "dev" for r in dev) and all(r["split"] == "test" for r in test)
    cats = Counter(r["scenario"] for r in rows)
    assert cats == {
        "rag_paraphrase": 20, "rag_multi_policy": 12, "rag_product_faq": 8, "rag_abstain_nearmiss": 8,
    }
    for r in rows:
        exp = r["expected"]
        assert exp["outcome"] == "info"
        if r["scenario"] == "rag_abstain_nearmiss":
            assert exp.get("answer_any") and exp.get("answer_not_any")
        else:
            assert exp.get("cite_any") and (exp.get("answer_any") or exp.get("answer_groups"))


def test_grader_answer_groups():
    from as_agent.eval.grader import grade_case

    case = {"expected": {"outcome": "info", "answer_groups": [["15"], ["卖家", "商家"]]}, "turns": ["x"]}
    assert grade_case(case, new_aftersales=[], final_answers=["15 日内可退，商家承担运费"], order_after=None)["passed"]
    bad = grade_case(case, new_aftersales=[], final_answers=["15 日内可退"], order_after=None)
    assert not bad["passed"] and any("group" in r for r in bad["reasons"])
