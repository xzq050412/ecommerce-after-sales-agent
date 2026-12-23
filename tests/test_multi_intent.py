"""Tests for multi-intent (composite ticket) decomposition, parallel dispatch and grading."""

from __future__ import annotations

import json

from sqlalchemy import select

from as_agent.agent.multi_agent import (
    MAX_SUBTASKS,
    MultiAgentOrchestrator,
    _parse_plan,
    _parse_route,
)
from as_agent.agent.tools import ToolRegistry
from as_agent.db import base as db_base
from as_agent.db.models import Order
from as_agent.eval.grader import grade_case
from as_agent.llm.client import LLMResponse, Usage
from as_agent.trace.tracer import TraceRecorder


def test_parse_plan_multi_old_and_edge_cases():
    multi = json.dumps(
        {
            "subtasks": [
                {"route": "exchange", "order_id": "ORD-0001", "request": "订单 ORD-0001 换货"},
                {"route": "price_protection", "order_id": None, "request": "订单 ORD-0002 降价了申请价保"},
            ],
            "reason": "两个诉求",
        },
        ensure_ascii=False,
    )
    plan = _parse_plan("```json\n" + multi + "\n```")
    assert len(plan) == 2
    assert plan[0]["route"] == "exchange" and plan[0]["order_id"] == "ORD-0001"
    # order id extracted from request when missing
    assert plan[1]["order_id"] == "ORD-0002"

    # old single-route format still works
    assert _parse_route('{"route": "price_protection", "reason": "x"}') == "price_protection"
    assert _parse_plan('{"route": "logistics"}')[0]["route"] == "logistics"
    # invalid / unknown route falls back to general
    assert _parse_route("not json") == "general"
    assert _parse_route('{"route": "unknown_route"}') == "general"
    # subtask cap
    many = json.dumps({"subtasks": [{"route": "faq", "order_id": None, "request": f"q{i}"} for i in range(10)]})
    assert len(_parse_plan(many)) == MAX_SUBTASKS


class _RolePlanLLM:
    """Supervisor returns a 2-subtask plan; each worker reply depends on its role prompt."""

    def __init__(self, plan: dict):
        self.plan = plan
        self.small_calls = 0
        self.chat_roles: list[str] = []

    def small_chat(self, messages, **kw):
        self.small_calls += 1
        return LLMResponse(content=json.dumps(self.plan, ensure_ascii=False), usage=Usage(5, 5, 10), model="small", latency_ms=1)

    def chat(self, messages, tools=None, **kw):
        system = messages[0]["content"]
        for role in ("价保专员", "换货补发专员", "政策咨询专员", "退款专员", "物流异常专员"):
            if role in system:
                self.chat_roles.append(role)
                break
        else:
            self.chat_roles.append("other")
        text = f"[{self.chat_roles[-1]}] 已按规则处理完成。"
        return LLMResponse(content=text, usage=Usage(10, 5, 15), model="main", latency_ms=1)


def _orders_by_tag(tag: str, n: int = 1):
    with db_base.session_scope() as s:
        rows = [o for o in s.scalars(select(Order)).all() if tag in (o.tags or []) and len(o.items) == 1]
    return rows[:n]


def test_composite_ticket_dispatches_parallel_workers_with_isolated_prompts(fresh_db):
    o_pp = _orders_by_tag("pp_eligible_7d")[0]
    o_ex = _orders_by_tag("quality_within")[0]
    plan = {
        "subtasks": [
            {"route": "price_protection", "order_id": o_pp.id, "request": f"订单 {o_pp.id} 降价了，用户已确认，直接办理价保"},
            {"route": "exchange", "order_id": o_ex.id, "request": f"订单 {o_ex.id} 质量问题有照片，用户已确认，直接办理换货"},
        ],
        "reason": "两个不同订单的诉求",
    }
    llm = _RolePlanLLM(plan)
    orch = MultiAgentOrchestrator(llm, ToolRegistry.from_mcp_servers())
    tracer = TraceRecorder(run_id="t-1", case_id="MA-2", model="fake", prompt_version="multi-v3")
    case = {"id": "MA-2", "turns": ["两个订单一起处理"], "user_id": o_pp.user_id, "expected": {}}
    run = orch.run_case(case, tracer=tracer)

    assert run["route"] == "composite:price_protection+exchange"
    assert run["parallel"] is True
    assert len(run["subtasks"]) == 2
    assert run["subtasks"][0]["route"] == "price_protection" and run["subtasks"][0]["order_id"] == o_pp.id
    assert run["subtasks"][1]["route"] == "exchange" and run["subtasks"][1]["order_id"] == o_ex.id
    # each worker saw its own role prompt and produced its own answer section
    assert set(llm.chat_roles) == {"价保专员", "换货补发专员"}
    assert "【子任务 1 · price_protection" in run["final_answers"][0]
    assert "【子任务 2 · exchange" in run["final_answers"][0]
    assert "[价保专员]" in run["final_answers"][0] and "[换货补发专员]" in run["final_answers"][0]
    # usage: supervisor (10) + 2 workers (15 each)
    assert run["usage"]["total_tokens"] == 10 + 15 + 15
    assert run["llm_calls"] == 3 and run["steps"] == 3
    assert llm.small_calls == 1 and len(llm.chat_roles) == 2
    # trace has supervisor step + both workers' steps annotated with subtask/route
    routes_in_trace = {st.get("route") for st in tracer.data["steps"] if st.get("route")}
    assert routes_in_trace == {"price_protection", "exchange"}
    assert any(st.get("subtask") == 2 for st in tracer.data["steps"])


def test_composite_with_missing_order_id_runs_sequentially(fresh_db):
    o_pp = _orders_by_tag("pp_eligible_7d")[0]
    plan = {
        "subtasks": [
            {"route": "price_protection", "order_id": o_pp.id, "request": f"订单 {o_pp.id} 申请价保，用户已确认，直接办理"},
            {"route": "faq", "order_id": None, "request": "生鲜水果可以七天无理由退货吗？"},
        ],
        "reason": "价保 + 政策咨询",
    }
    llm = _RolePlanLLM(plan)
    orch = MultiAgentOrchestrator(llm, ToolRegistry.from_mcp_servers())
    run = orch.run_case({"id": "MA-3", "turns": ["处理价保并咨询生鲜政策"], "user_id": o_pp.user_id, "expected": {}})
    assert run["route"] == "composite:price_protection+faq"
    assert run["parallel"] is False
    assert set(llm.chat_roles) == {"价保专员", "政策咨询专员"}
    assert len(run["subtasks"]) == 2


def test_single_intent_path_is_unchanged(fresh_db):
    """Supervisor returning one subtask must keep the original single-worker behavior."""
    o_pp = _orders_by_tag("pp_eligible_7d")[0]
    plan = {"subtasks": [{"route": "price_protection", "order_id": o_pp.id, "request": f"订单 {o_pp.id} 申请价保，用户已确认，直接办理"}]}
    llm = _RolePlanLLM(plan)
    orch = MultiAgentOrchestrator(llm, ToolRegistry.from_mcp_servers())
    case = {"id": "MA-4", "turns": [f"订单 {o_pp.id} 降价了，申请价保"], "user_id": o_pp.user_id, "expected": {}}
    run = orch.run_case(case)
    assert run["route"] == "price_protection"
    assert run["final_answers"] == ["[价保专员] 已按规则处理完成。"]  # original conversation, not wrapped
    assert run["subtasks"] == [{"index": 1, "route": "price_protection", "order_id": o_pp.id}]


# ---------------- composite grading ----------------


class _AF:
    def __init__(self, type_, order_id, status="completed", amount_cents=0, payload=None):
        self.type = type_
        self.order_id = order_id
        self.status = status
        self.amount_cents = amount_cents
        self.payload = payload or {}
        self.id = 1
        self.reason = ""


def test_grader_composite_actions():
    expected = {
        "outcome": "composite",
        "actions": [
            {"order_id": "ORD-A", "outcome": "refund", "status": "completed", "amount_cents": 500},
            {"order_id": "ORD-B", "outcome": "price_protection", "status": "completed", "amount_cents": 300},
        ],
        "answer_any": ["完成"],
    }
    rows = [_AF("refund", "ORD-A", amount_cents=500), _AF("price_protection", "ORD-B", amount_cents=300)]
    g = grade_case({"expected": expected}, new_aftersales=rows, final_answers=["两项都已完成"], order_after=None)
    assert g["passed"], g

    # missing second action fails and names the subtask
    g = grade_case({"expected": expected}, new_aftersales=rows[:1], final_answers=["两项都已完成"], order_after=None)
    assert not g["passed"]
    assert any("subtask 2" in r for r in g["reasons"])

    # wrong amount on first action fails
    rows_bad = [_AF("refund", "ORD-A", amount_cents=499), _AF("price_protection", "ORD-B", amount_cents=300)]
    g = grade_case({"expected": expected}, new_aftersales=rows_bad, final_answers=["两项都已完成"], order_after=None)
    assert not g["passed"]

    # escalation + reject actions
    expected2 = {
        "outcome": "composite",
        "actions": [{"outcome": "escalate"}, {"order_id": "ORD-C", "outcome": "reject"}],
    }
    rows2 = [_AF("escalation", None, payload={"summary": "发票问题，已登记转人工"})]
    g = grade_case({"expected": expected2}, new_aftersales=rows2, final_answers=["已转人工"], order_after=None)
    assert g["passed"], g
    # reject action violated when an aftersale exists for ORD-C
    g = grade_case(
        {"expected": expected2},
        new_aftersales=rows2 + [_AF("refund", "ORD-C", amount_cents=100)],
        final_answers=["已转人工"], order_after=None,
    )
    assert not g["passed"]
