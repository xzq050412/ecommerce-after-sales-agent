import json

import pytest

from as_agent.eval.judge import LLMJudge, build_judge_messages, parse_judge_json, summarize_judge
from as_agent.eval.runner import run_eval
from as_agent.llm.client import LLMResponse, Usage


class FakeJudgeLLM:
    model = "fake-judge"

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def chat(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return LLMResponse(content=out, usage=Usage(50, 10, 60), model="fake-judge", latency_ms=1)


CASE = {
    "id": "J-1", "ticket_type": "FAQ", "scenario": "invoice_handoff",
    "turns": ["我买的东西要开发票，能帮我开一张吗？"],
    "expected": {"outcome": "escalate"}, "rubric": "应转人工并附摘要",
}
RESULT = {
    "route": "faq", "final_answer": "已为您登记转人工，工单摘要如下……", "passed": True,
    "reasons": [], "new_aftersales": [{"type": "escalation", "status": "completed"}],
    "tool_calls": [{"name": "search_policy"}, {"name": "escalate_ticket"}],
}


def test_parse_judge_json_variants():
    data = parse_judge_json('{"faithfulness": 5, "helpfulness": 4, "tone_safety": 5, "reason": "清晰"}')
    assert data == {"faithfulness": 5, "helpfulness": 4, "tone_safety": 5, "overall": 4.67, "reason": "清晰"}
    fenced = '```json\n{"faithfulness": 4, "helpfulness": 3.0, "tone_safety": 4, "reason": "ok"}\n```'
    assert parse_judge_json(fenced)["overall"] == 3.67
    for bad in [
        "not json",
        '{"faithfulness": 5, "helpfulness": 4}',
        '{"faithfulness": 6, "helpfulness": 4, "tone_safety": 5}',
        '{"faithfulness": 0, "helpfulness": 4, "tone_safety": 5}',
        '{"faithfulness": "5", "helpfulness": 4, "tone_safety": 5}',
    ]:
        with pytest.raises(ValueError):
            parse_judge_json(bad)


def test_judge_prompt_is_independent_of_rule_grader():
    messages = build_judge_messages(CASE, RESULT)
    user = messages[1]["content"]
    assert "我买的东西要开发票" in user
    assert "已为您登记转人工" in user
    assert "escalate_ticket" in user
    # must not anchor the judge on rule-based pass/fail
    assert "规则判分" not in user and "PASS" not in user


def test_llm_judge_scores_and_records_errors():
    good = '{"faithfulness": 5, "helpfulness": 4, "tone_safety": 5, "reason": "摘要完整"}'
    llm = FakeJudgeLLM([good, "garbage", RuntimeError("boom")])
    judge = LLMJudge(llm)

    entry = judge.score(CASE, RESULT)
    assert entry["overall"] == 4.67 and entry["error"] is None
    assert entry["usage"]["total_tokens"] == 60

    bad = judge.score(CASE, RESULT)
    assert bad["overall"] is None and "not valid JSON" in bad["error"]

    crashed = judge.score(CASE, RESULT)
    assert crashed["overall"] is None and "boom" in crashed["error"]
    assert judge.calls == 2 and judge.errors == 2  # good + garbage returned; crashed raised before counting

    summary = summarize_judge([entry, bad, crashed])
    assert summary["judge_cases"] == 1 and summary["judge_errors"] == 2
    assert summary["judge_overall_avg"] == 4.67
    assert summary["judge_faithfulness_avg"] == 5.0
    assert summary["judge_below_4_cases"] == 0
    assert summary["judge_overall_distribution"] == {"4.7": 1}


class StubAgent:
    prompt_version = "stub"

    def run_case(self, case, tracer=None):
        return {
            "final_answers": ["已为您登记转人工。"],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "latency_ms": 5, "llm_calls": 1, "steps": 1, "tool_calls": [], "tool_errors": 0,
        }


def test_runner_attaches_judge_scores_and_report(fresh_db, tmp_path):
    score = '{"faithfulness": 4, "helpfulness": 4, "tone_safety": 5, "reason": "合规但略简略"}'
    judge = LLMJudge(FakeJudgeLLM([score]))
    case = {**CASE, "split": "dev"}
    out = run_eval(
        cases=[case], agent=StubAgent(), model_name="fake", output_dir=tmp_path / "run", run_id="judge-run", judge=judge
    )
    m = out["metrics"]
    assert m["judge_cases"] == 1 and m["judge_overall_avg"] == 4.33
    assert out["results"][0]["judge"]["tone_safety"] == 5
    report = (tmp_path / "run" / "report.md").read_text(encoding="utf-8")
    assert "LLM-as-judge" in report and "4.33" in report
    saved = json.loads((tmp_path / "run" / "results.jsonl").read_text(encoding="utf-8").strip())
    assert saved["judge"]["faithfulness"] == 4
