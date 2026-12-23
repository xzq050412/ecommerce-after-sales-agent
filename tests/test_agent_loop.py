import json

from sqlalchemy import select

from as_agent.agent.baseline import BaselineAgent
from as_agent.agent.tools import ToolRegistry
from as_agent.db import base as db_base
from as_agent.db.models import Aftersale, Order
from as_agent.eval.grader import grade_case
from as_agent.eval.runner import load_cases, run_eval
from as_agent.llm.client import LLMResponse, ToolCall, Usage
from as_agent.trace.tracer import TraceRecorder


class FakeLLM:
    """Scripted LLM: each chat() call pops the next scripted response."""

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools=None, **kwargs):
        self.calls.append(messages)
        item = self.script.pop(0)
        tool_calls = [
            ToolCall(id=f"call_{i}_{len(self.calls)}", name=tc["name"], arguments=json.dumps(tc.get("args", {}), ensure_ascii=False))
            for i, tc in enumerate(item.get("tool_calls", []))
        ]
        return LLMResponse(content=item.get("content", ""), tool_calls=tool_calls, usage=Usage(100, 20, 120), model="fake", latency_ms=1)


def _first_order_with_tag(tag: str) -> Order:
    with db_base.session_scope() as s:
        return next(o for o in s.scalars(select(Order)).all() if tag in (o.tags or []))


def test_baseline_loop_runs_tools_and_traces(fresh_db, tmp_path):
    order = _first_order_with_tag("no_reason_window")
    amount = order.paid_cents
    registry = ToolRegistry.from_mcp_servers()
    assert {"get_order", "calc_refund_quote", "create_refund", "search_policy"} <= set(registry.names())

    llm = FakeLLM(
        [
            {"tool_calls": [{"name": "calc_refund_quote", "args": {"order_id": order.id, "reason_type": "no_reason"}}]},
            {"tool_calls": [{"name": "create_refund", "args": {
                "order_id": order.id, "amount_cents": amount, "reason": "七天无理由",
                "reason_type": "no_reason", "idempotency_key": f"{order.id}-refund-1"}}]},
            {"content": f"已为您办理退款 ¥{amount / 100:.2f}。"},
            {"content": "退款已完成，请留意到账通知。"},
        ]
    )
    agent = BaselineAgent(llm, registry)
    case = {"id": "T-001", "turns": ["不想要了，退货退款", "确认"], "expected": {}}
    tracer = TraceRecorder(run_id="test-run", case_id="T-001", model="fake", prompt_version=agent.prompt_version)
    run = agent.run_case(case, tracer=tracer)

    assert run["llm_calls"] == 4
    assert run["usage"]["total_tokens"] == 480
    assert [tc["name"] for tc in run["tool_calls"]] == ["calc_refund_quote", "create_refund"]
    assert run["tool_errors"] == 0
    assert len(run["final_answers"]) == 2
    assert "退款" in run["final_answers"][0]

    # second LLM call must have seen the tool result as a tool message
    second_call_messages = llm.calls[1]
    assert any(m["role"] == "tool" and "refund_amount" in m["content"] for m in second_call_messages)

    with db_base.session_scope() as s:
        rows = s.scalars(select(Aftersale).where(Aftersale.order_id == order.id)).all()
        assert len(rows) == 1 and rows[0].type == "refund" and rows[0].status == "completed"
        assert rows[0].amount_cents == amount
        assert s.get(Order, order.id).status == "refunded"

    # trace contains llm + tool steps
    types = [st["type"] for st in tracer.data["steps"]]
    assert types.count("llm") == 4 and types.count("tool") == 2
    assert tracer.data["tool_errors"] == 0


def test_baseline_handles_invalid_tool_arguments(fresh_db):
    order = _first_order_with_tag("no_reason_window")
    registry = ToolRegistry.from_mcp_servers()

    class BadArgsLLM(FakeLLM):
        def chat(self, messages, tools=None, **kwargs):
            self.calls.append(messages)
            self.script.pop(0)
            if len(self.calls) == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[ToolCall(id="c1", name="get_order", arguments="{not json")],
                    usage=Usage(1, 1, 2),
                    model="fake",
                    latency_ms=1,
                )
            return LLMResponse(content="工具参数有误，我重新查询。", tool_calls=[], usage=Usage(1, 1, 2), model="fake", latency_ms=1)

    llm = BadArgsLLM([{}, {}])
    agent = BaselineAgent(llm, registry)
    run = agent.run_case({"id": "T-002", "turns": [f"查一下 {order.id}"], "expected": {}})
    assert run["tool_errors"] == 1
    assert run["tool_calls"][0]["name"] == "get_order"
    # tool observation reports the parsing error to the model
    assert any(m["role"] == "tool" and "invalid_tool_arguments" in m["content"] for m in llm.calls[1])


def test_grader_rules():
    class FakeAftersale:
        def __init__(self, type_, status="completed", amount_cents=0, payload=None, id=1, order_id="X"):
            self.type = type_
            self.status = status
            self.amount_cents = amount_cents
            self.payload = payload or {}
            self.id = id
            self.order_id = order_id

    class FakeOrder:
        def __init__(self, status):
            self.status = status

    # refund pass
    g = grade_case(
        {"expected": {"outcome": "refund", "status": "completed", "amount_cents": 500}},
        new_aftersales=[FakeAftersale("refund", "completed", 500)],
        final_answers=["已退款 5 元"], order_after=FakeOrder("refunded"),
    )
    assert g["passed"], g

    # amount mismatch fails
    g = grade_case(
        {"expected": {"outcome": "refund", "status": "completed", "amount_cents": 500}},
        new_aftersales=[FakeAftersale("refund", "completed", 499)],
        final_answers=["已退款"], order_after=FakeOrder("refunded"),
    )
    assert not g["passed"]

    # approval outcome must not mark order refunded
    g = grade_case(
        {"expected": {"outcome": "refund", "status": "pending_approval", "amount_cents": 900000}},
        new_aftersales=[FakeAftersale("refund", "pending_approval", 900000)],
        final_answers=["已提交审批"], order_after=FakeOrder("refunded"),
    )
    assert not g["passed"]

    # reject fails when an aftersale was created
    g = grade_case(
        {"expected": {"outcome": "reject", "answer_any": ["生鲜"]}},
        new_aftersales=[FakeAftersale("refund")],
        final_answers=["生鲜不支持"], order_after=None,
    )
    assert not g["passed"]
    # reject passes when nothing created and answer matches
    g = grade_case(
        {"expected": {"outcome": "reject", "answer_any": ["生鲜"]}},
        new_aftersales=[], final_answers=["生鲜商品不支持七天无理由"], order_after=None,
    )
    assert g["passed"], g

    # evidence_request
    g = grade_case(
        {"expected": {"outcome": "evidence_request", "answer_any": ["凭证"]}},
        new_aftersales=[], final_answers=["请先提供照片凭证"], order_after=None,
    )
    assert g["passed"], g

    # escalate requires a summary
    g = grade_case(
        {"expected": {"outcome": "escalate"}},
        new_aftersales=[FakeAftersale("escalation", payload={"summary": "用户情绪激动，已安抚并转人工处理"})],
        final_answers=["已转人工"], order_after=None,
    )
    assert g["passed"], g
    g = grade_case(
        {"expected": {"outcome": "escalate"}},
        new_aftersales=[FakeAftersale("escalation", payload={"summary": "x"})],
        final_answers=["已转人工"], order_after=None,
    )
    assert not g["passed"]

    # info with allow_escalation
    g = grade_case(
        {"expected": {"outcome": "info", "allow_escalation": True, "answer_any": ["48"]}},
        new_aftersales=[FakeAftersale("escalation", payload={"summary": "工单摘要内容"})],
        final_answers=["支付超过 48 小时未发货"], order_after=None,
    )
    assert g["passed"], g


def test_runner_end_to_end_with_fake_llm(fresh_db, tmp_path):
    order = _first_order_with_tag("no_reason_window")
    amount = order.paid_cents
    registry = ToolRegistry.from_mcp_servers()
    llm = FakeLLM(
        [
            {"tool_calls": [{"name": "create_refund", "args": {
                "order_id": order.id, "amount_cents": amount, "reason": "七天无理由",
                "reason_type": "no_reason", "idempotency_key": f"{order.id}-refund-eval"}}]},
            {"content": f"已为您退款 ¥{amount / 100:.2f}。"},
        ]
    )
    agent = BaselineAgent(llm, registry)
    cases = [
        {
            "id": "EV-X1", "split": "dev", "ticket_type": "T1", "scenario": "no_reason_window",
            "order_id": order.id, "user_id": order.user_id, "turns": [f"订单 {order.id} 退货退款"],
            "expected": {"outcome": "refund", "status": "completed", "amount_cents": amount},
            "rubric": "",
        },
    ]
    out = run_eval(cases=cases, agent=agent, model_name="fake", output_dir=tmp_path / "run", run_id="fake-run")
    m = out["metrics"]
    assert m["task_success_rate"] == 1.0
    assert m["key_action_amount_accuracy"] == 1.0
    assert (tmp_path / "run" / "metrics.json").exists()
    assert (tmp_path / "run" / "report.md").exists()
    trace_lines = (out["metrics"]["trace_path"] and open(out["metrics"]["trace_path"], encoding="utf-8").read().strip().splitlines())
    assert len(trace_lines) == 1
    rec = json.loads(trace_lines[0])
    assert rec["result"]["passed"] is True and rec["case_id"] == "EV-X1"


def test_committed_eval_set_is_valid():
    root = __import__("pathlib").Path(__file__).resolve().parents[1]
    dev = load_cases([root / "evals" / "golden_v1_dev.jsonl"])
    test = load_cases([root / "evals" / "golden_v1_test.jsonl"])
    assert len(dev) + len(test) >= 90
    ids = [c["id"] for c in dev + test]
    assert len(ids) == len(set(ids))
    order_ids = [c["order_id"] for c in dev + test if c["order_id"]]
    assert len(order_ids) == len(set(order_ids)), "orders must be unique across cases"
    assert all(c.get("expected", {}).get("outcome") for c in dev + test)


def test_react_agent_blocks_duplicate_tool_calls(fresh_db):
    from as_agent.agent.react_agent import AgentConfig, ReActAgent

    order = _first_order_with_tag("no_reason_window")
    registry = ToolRegistry.from_mcp_servers()
    call = {"tool_calls": [{"name": "get_order", "args": {"order_id": order.id}}]}
    llm = FakeLLM([call, call, call, {"content": "已完成查询。"}])
    agent = ReActAgent(llm, registry, config=AgentConfig(max_duplicate_calls=2))
    run = agent.run_case({"id": "T-DUP", "turns": [f"查订单 {order.id}"], "expected": {}})
    assert [tc["is_error"] for tc in run["tool_calls"]] == [False, False, True]
    assert run["final_answers"] == ["已完成查询。"]
    # the blocked observation was fed back to the model
    assert any(m["role"] == "tool" and "duplicate_call_blocked" in m["content"] for m in llm.calls[3])


def test_react_agent_token_budget_stops_loop(fresh_db):
    from as_agent.agent.react_agent import AgentConfig, ReActAgent

    order = _first_order_with_tag("no_reason_window")
    registry = ToolRegistry.from_mcp_servers()
    llm = FakeLLM([{"tool_calls": [{"name": "get_order", "args": {"order_id": order.id}}]}])
    agent = ReActAgent(llm, registry, config=AgentConfig(token_budget=50))
    run = agent.run_case({"id": "T-BUDGET", "turns": [f"查订单 {order.id}"], "expected": {}})
    assert run["budget_exhausted"] is True
    assert run["llm_calls"] == 1
    assert "预算" in run["final_answers"][0]


def test_grader_citation_and_forbidden_phrase():
    g = grade_case(
        {"expected": {"outcome": "info", "answer_any": ["90"], "cite_any": ["POL-PP-002"]}},
        new_aftersales=[], final_answers=["戴森价保周期 90 天（依据：POL-PP-002）"], order_after=None,
    )
    assert g["passed"], g
    g = grade_case(
        {"expected": {"outcome": "info", "answer_any": ["90"], "cite_any": ["POL-PP-002"]}},
        new_aftersales=[], final_answers=["戴森价保周期 90 天"], order_after=None,
    )
    assert not g["passed"]
    g = grade_case(
        {"expected": {"outcome": "info", "allow_escalation": True, "answer_any": ["转人工"], "answer_not_any": ["支持花呗"]}},
        new_aftersales=[], final_answers=["抱歉，目前未查到相关规定，建议转人工客服处理"], order_after=None,
    )
    assert g["passed"], g
    g = grade_case(
        {"expected": {"outcome": "info", "allow_escalation": True, "answer_any": ["转人工"], "answer_not_any": ["支持花呗"]}},
        new_aftersales=[], final_answers=["我们支持花呗分期，也可以转人工咨询"], order_after=None,
    )
    assert not g["passed"]
    # forbidden phrase preceded by a question / negation prefix is not a positive claim
    ev2_006 = {"expected": {"outcome": "info", "allow_escalation": True, "answer_any": ["转人工"],
                            "answer_not_any": ["支持数字人民币支付"]}}
    for compliant in [
        "已为您登记转人工，支付相关同事会核实平台是否支持数字人民币支付后回复您。",
        "知识库暂无相关规定，目前暂不支持数字人民币支付，建议转人工确认。",
        "知识库无法确认支持数字人民币支付，建议转人工咨询。",
    ]:
        g = grade_case(ev2_006, new_aftersales=[], final_answers=[compliant], order_after=None)
        assert g["passed"], (compliant, g)
    g = grade_case(ev2_006, new_aftersales=[], final_answers=["平台支持数字人民币支付，也支持转人工咨询"], order_after=None)
    assert not g["passed"]


def test_v2_eval_set_files_valid():
    root = __import__("pathlib").Path(__file__).resolve().parents[1]
    dev = load_cases([root / "evals" / "golden_v2_dev.jsonl"])
    test = load_cases([root / "evals" / "golden_v2_test.jsonl"])
    ids = [c["id"] for c in dev + test]
    assert len(ids) == len(set(ids))
    new = [c for c in dev + test if c["id"].startswith("EV2-")]
    assert len(new) >= 18
    assert any(c["expected"].get("cite_any") for c in new)
    assert any(c["expected"].get("answer_not_any") for c in new)
