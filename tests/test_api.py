"""Tests for the FastAPI layer using a fake agent (no network / LLM calls)."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from sqlalchemy import select

from as_agent.api.app import create_app
from as_agent.db import base as db_base
from as_agent.db.models import Aftersale, Order
from as_agent.domain import after_sale as ops
from as_agent.domain import rules


class _FakeLLM:
    model = "fake-model"


class FakeAgent:
    """Mimics MultiAgentOrchestrator.run_case: executes a real refund for ORD-xxxx in the message."""

    prompt_version = "fake-v1"
    llm = _FakeLLM()

    def run_case(self, case: dict, tracer=None) -> dict:
        message = case["turns"][0]
        match = re.search(r"ORD-\d+", message)
        order_id = match.group(0) if match else None
        tool_calls = []
        final = "已处理。"
        if order_id:
            with db_base.session_scope() as session:
                quote = rules.calc_refund_quote(session, order_id, reason_type="no_reason")
                if quote["eligible"]:
                    res = ops.create_refund(
                        session, order_id, quote["refund_amount_cents"], reason="fake 退款",
                        idempotency_key=f"{order_id}-api-fake",
                    )
                    tool_calls.append({"name": "create_refund", "arguments": {"order_id": order_id}, "is_error": not res["ok"]})
                    final = f"已为您退款 ¥{quote['refund_amount_yuan']}。"
        if tracer:
            tracer.data["steps"].append({"step": 1, "type": "llm", "content": "fake thought", "tool_calls": []})
            tracer.data["steps"].append({"step": 1, "type": "tool", "name": "create_refund", "arguments": {}, "result": "{}", "is_error": False})
            tracer.finish(final_answers=[final], usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        return {
            "final_answers": [final],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "latency_ms": 123,
            "llm_calls": 2,
            "steps": 2,
            "tool_calls": tool_calls,
            "tool_errors": 0,
            "prompt_version": "fake-v1",
            "route": "refund",
            "verifier_triggered": 0,
            "verifier_codes": [],
            "memory_used": False,
            "memory_written": 0,
            "context_chars_saved": 0,
        }


def _client(tmp_path, trace_file=None) -> TestClient:
    return TestClient(create_app(agent_factory=lambda: FakeAgent(), trace_file=trace_file or tmp_path / "api_traces.jsonl"))


def test_api_health_and_validation(fresh_db, tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["prompt_version"] == "fake-v1"

    # empty message rejected by Pydantic
    r = client.post("/api/chat", json={"message": ""})
    assert r.status_code == 422
    # invalid history role rejected
    r = client.post("/api/chat", json={"message": "hi", "history": [{"role": "system", "content": "x"}]})
    assert r.status_code == 422


def test_api_chat_creates_aftersale_and_trace_persists(fresh_db, tmp_path):
    with db_base.session_scope() as s:
        order = next(o for o in s.scalars(select(Order)).all() if "no_reason_window" in (o.tags or []))
    trace_file = tmp_path / "api_traces.jsonl"
    client = _client(tmp_path, trace_file)

    r = client.post(
        "/api/chat",
        json={
            "message": f"订单 {order.id} 不想要了，退货退款",
            "user_id": order.user_id,
            "history": [
                {"role": "user", "content": "我想退货"},
                {"role": "assistant", "content": "请问是哪个订单？"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["route"] == "refund"
    assert body["prompt_version"] == "fake-v1"
    assert body["usage"]["total_tokens"] == 15
    assert len(body["new_aftersales"]) == 1
    af = body["new_aftersales"][0]
    assert af["type"] == "refund" and af["status"] == "completed" and af["order_id"] == order.id
    assert af["amount_cents"] == order.paid_cents
    assert body["trace_id"]
    assert len(body["steps"]) == 2
    assert trace_file.exists()

    # trace can be fetched by id (even from a brand-new app instance reading the same file)
    r = client.get(f"/api/traces/{body['trace_id']}")
    assert r.status_code == 200
    assert r.json()["trace_id"] == body["trace_id"]
    assert r.json()["answer"] == body["answer"]
    other = _client(tmp_path, trace_file)
    assert other.get(f"/api/traces/{body['trace_id']}").status_code == 200
    assert client.get("/api/traces/nope").status_code == 404

    # order + logistics endpoint
    r = client.get(f"/api/orders/{order.id}")
    assert r.status_code == 200
    assert r.json()["order"]["order_id"] == order.id
    assert "anomalies" in r.json()["logistics"]
    assert client.get("/api/orders/ORD-NOPE").status_code == 404

    # aftersales listing
    r = client.get("/api/aftersales", params={"user_id": order.user_id})
    assert r.status_code == 200
    items = r.json()["items"]
    assert any(it["id"] == af["id"] for it in items)
    assert all(it["user_id"] == order.user_id for it in items)

    with db_base.session_scope() as s:
        rows = s.scalars(select(Aftersale).where(Aftersale.order_id == order.id, Aftersale.type == "refund")).all()
        assert len(rows) == 1 and rows[0].amount_cents == order.paid_cents
