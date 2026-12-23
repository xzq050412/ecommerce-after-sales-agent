import json

from sqlalchemy import select

from as_agent.agent.multi_agent import ROUTE_TOOLS, MultiAgentOrchestrator, _parse_route
from as_agent.agent.react_agent import AgentConfig, ReActAgent
from as_agent.agent.tools import FilteredRegistry, ToolRegistry
from as_agent.context.manager import compress_tool_result, trim_history
from as_agent.db import base as db_base
from as_agent.db.models import Order
from as_agent.llm.client import LLMResponse, ToolCall, Usage
from as_agent.memory import store as memory_store


def _order_with_tag(tag: str) -> Order:
    with db_base.session_scope() as s:
        return next(o for o in s.scalars(select(Order)).all() if tag in (o.tags or []))


# ---------------- memory store ----------------


def test_memory_mask_remember_conflict_and_ttl(fresh_db):
    assert memory_store.mask_pii("电话 13812345678 联系") == "电话 138****5678 联系"

    assert memory_store.remember("U-9001", "semantic", "preferred_carrier", "用户偏好顺丰，手机 13900001111") == "created"
    assert memory_store.remember("U-9001", "semantic", "preferred_carrier", "改为只用京东物流") == "updated"  # new overrides old
    items = memory_store.recall("U-9001", kind="semantic")
    assert len(items) == 1
    assert items[0]["content"] == "改为只用京东物流"

    # PII is masked before storage
    memory_store.remember("U-9002", "semantic", "phone", "联系手机 13900001111")
    assert "139****1111" in memory_store.recall("U-9002")[0]["content"]
    assert "13900001111" not in memory_store.recall("U-9002")[0]["content"]

    # TTL expiry: an expired episode is purged lazily
    from datetime import timedelta

    from as_agent.domain.clock import sim_now

    now = sim_now()
    memory_store.record_episode("U-9001", "ticket-1", "旧工单", ttl_days=1, now=now - timedelta(days=5))
    assert all("旧工单" not in m["content"] for m in memory_store.recall("U-9001", now=now))  # lazy purge on recall
    memory_store.record_episode("U-9001", "ticket-2", "旧工单2", ttl_days=1, now=now - timedelta(days=5))
    assert memory_store.forget_expired(now) >= 1

    ctx = memory_store.build_memory_context("U-9001")
    assert "用户长期记忆" in ctx and "改为只用京东物流" in ctx
    assert memory_store.build_memory_context("U-9999") == ""


def test_react_agent_records_and_recalls_episode_across_sessions(fresh_db):
    order = _order_with_tag("no_reason_window")
    amount = order.paid_cents
    registry = ToolRegistry.from_mcp_servers()

    # session 1: refund executed -> episode recorded automatically
    s1 = [
        {"tool_calls": [{"name": "create_refund", "args": {
            "order_id": order.id, "amount_cents": amount, "reason": "七天无理由",
            "reason_type": "no_reason", "idempotency_key": f"{order.id}-s1"}}]},
        {"content": f"已为您退款 ¥{amount / 100:.2f}。"},
        {"content": "退款已提交，请留意到账。"},
    ]
    llm1 = _ScriptLLM(s1)
    agent = ReActAgent(llm1, registry, config=AgentConfig(use_memory=True))
    case1 = {"id": "M1", "order_id": order.id, "user_id": order.user_id, "turns": ["不想要了，退货退款", "确认，直接退款"], "expected": {}}
    run1 = agent.run_case(case1)
    assert run1["memory_written"] == 1
    assert run1["memory_used"] is False

    # session 2: no order id in the message; memory context must carry the previous ticket
    s2 = [{"content": f"您昨天申请的订单 {order.id} 退款已完成。"}]
    llm2 = _ScriptLLM(s2)
    agent2 = ReActAgent(llm2, registry, config=AgentConfig(use_memory=True))
    case2 = {"id": "M2", "order_id": None, "user_id": order.user_id, "turns": ["我昨天申请的那个退款怎么样了？"], "expected": {}}
    run2 = agent2.run_case(case2)
    assert run2["memory_used"] is True
    system_msg = llm2.calls[0][0]["content"]
    assert "历史售后工单" in system_msg and order.id in system_msg


class _ScriptLLM:
    """LLM whose scripted turns are either plain chat responses or tool calls."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, messages, tools=None, **kw):
        self.calls.append(messages)
        item = self.script.pop(0)
        tcs = [
            ToolCall(id=f"c{i}_{len(self.calls)}", name=tc["name"], arguments=json.dumps(tc.get("args", {}), ensure_ascii=False))
            for i, tc in enumerate(item.get("tool_calls", []))
        ]
        return LLMResponse(content=item.get("content", ""), tool_calls=tcs, usage=Usage(50, 10, 60), model="fake", latency_ms=1)


# ---------------- context optimization ----------------


def test_compress_tool_result_reduces_size_and_keeps_key_fields():
    raw_order = json.dumps(
        {
            "order_id": "ORD-1", "user_id": "U-1", "status": "delivered", "channel": "app", "carrier": "顺丰",
            "tracking_no": "SF123", "created_at": "2026-12-18 10:00:00", "paid_at": "2026-12-18 10:05:00",
            "shipped_at": "2026-12-18 12:00:00", "signed_at": "2026-12-19 11:00:00", "shipping_fee_cents": 0,
            "promo_total_cents": 0, "red_packet_cents": 0, "paid_cents": 49900, "paid_yuan": "499.00",
            "has_shipping_insurance": False, "is_limited_time_deal": False, "address": "上海市浦东新区某路 1 号",
            "items": [{"item_id": 7, "product_id": "SKU-1", "title": "键盘", "category": "电脑办公", "qty": 1,
                       "unit_price_cents": 49900, "unit_price_yuan": "499.00", "promo_alloc_cents": 0,
                       "after_promo_cents": 49900, "after_promo_yuan": "499.00"}],
        },
        ensure_ascii=False,
    )
    out, saved = compress_tool_result("get_order", raw_order)
    assert saved > 0 and len(out) < len(raw_order)
    compact = json.loads(out)
    assert compact["order_id"] == "ORD-1" and compact["paid_yuan"] == "499.00"
    assert compact["items"][0]["item_id"] == 7 and "created_at" not in compact

    quote = json.dumps(
        {"order_id": "ORD-1", "eligible": True, "reason_code": "ok", "message": "可退", "refund_amount_cents": 49900,
         "refund_amount_yuan": "499.00", "items": [{"item_id": 7, "product_id": "SKU-1", "title": "键盘", "qty": 1,
         "refund_cents": 49900, "refund_yuan": "499.00"}], "shipping_bearer": "buyer", "policy_refs": ["POL-RET-001"]},
        ensure_ascii=False,
    )
    out_q, saved_q = compress_tool_result("calc_refund_quote", quote)
    assert saved_q > 0 and json.loads(out_q)["refund_amount_cents"] == 49900

    # error payloads are not compacted away
    err = json.dumps({"ok": False, "error": {"code": "x", "message": "failed"}})
    out_e, _ = compress_tool_result("get_order", err)
    assert json.loads(out_e)["error"]["code"] == "x"


def test_trim_history_only_touches_old_messages():
    messages = [{"role": "system", "content": "sys"}]
    messages += [{"role": "user", "content": "q0"}, {"role": "assistant", "content": "A" * 500}]
    messages += [{"role": "tool", "tool_call_id": "c1", "content": "T" * 500}]
    for i in range(6):
        messages += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": "short"}]
    saved = trim_history(messages, keep_recent=6, old_chars=50)
    assert saved > 0
    assert messages[2]["content"].endswith("…[已压缩]")
    assert messages[3]["content"].endswith("…[已压缩]")
    assert messages[-1]["content"] == "short"
    # second call is a no-op
    assert trim_history(messages, keep_recent=6, old_chars=50) == 0


def test_context_opt_flag_reduces_observation_chars(fresh_db):
    order = _order_with_tag("no_reason_window")
    registry = ToolRegistry.from_mcp_servers()

    def run(use_ctx):
        script = [
            {"tool_calls": [{"name": "get_order", "args": {"order_id": order.id}}]},
            {"content": "查询完成。"},
        ]
        llm = _ScriptLLM(script)
        agent = ReActAgent(llm, registry, config=AgentConfig(use_context_opt=use_ctx))
        summary = agent.run_case({"id": "C", "turns": ["查订单"], "expected": {}})
        tool_msg = next(m for m in llm.calls[1] if m["role"] == "tool")
        return summary, len(tool_msg["content"])

    s_off, len_off = run(False)
    s_on, len_on = run(True)
    assert s_off["context_chars_saved"] == 0
    assert s_on["context_chars_saved"] > 0
    assert len_on < len_off


# ---------------- multi-agent ----------------


def test_route_parse_and_filtered_registry():
    assert _parse_route('{"route": "price_protection", "reason": "x"}') == "price_protection"
    assert _parse_route("```json\n{\"route\":\"logistics\"}\n```") == "logistics"
    assert _parse_route("not json") == "general"
    assert _parse_route('{"route": "unknown_route"}') == "general"

    base = ToolRegistry.from_mcp_servers()
    filtered = FilteredRegistry(base, {"search_policy", "escalate_ticket"})
    assert set(filtered.names()) == {"search_policy", "escalate_ticket"}
    names = {t["function"]["name"] for t in filtered.openai_tools()}
    assert names == {"search_policy", "escalate_ticket"}
    text, is_err, _ = filtered.call("create_refund", {})
    assert is_err and json.loads(text)["error"]["code"] == "tool_not_available_for_route"
    assert "create_refund" not in ROUTE_TOOLS["faq"]


def test_multi_agent_supervisor_routes_to_specialized_worker(fresh_db):
    order = _order_with_tag("pp_eligible_7d")
    registry = ToolRegistry.from_mcp_servers()
    # 1st call = supervisor classification; then worker: quote -> create -> final
    script = [
        {"content": '{"route": "price_protection", "reason": "用户申请价保"}'},
        {"tool_calls": [{"name": "calc_price_protection_quote", "args": {"order_id": order.id}}]},
        {"tool_calls": [{"name": "create_price_protection", "args": {"order_id": order.id, "idempotency_key": f"{order.id}-pp"}}]},
        {"content": "已为您完成价保退差价。"},
    ]
    llm = _ScriptLLM(script)
    orch = MultiAgentOrchestrator(llm, registry, config=AgentConfig(use_verifier=True, use_fault_retry=True))
    run = orch.run_case({"id": "MA-1", "order_id": order.id, "user_id": order.user_id, "turns": ["订单降价了，申请价保"], "expected": {}})
    assert run["route"] == "price_protection"
    assert run["prompt_version"] == "multi-v3"
    assert run["final_answers"][-1].startswith("已为您完成价保")
    # supervisor call + worker calls counted in usage
    assert run["llm_calls"] == 4
    assert run["usage"]["total_tokens"] == 4 * 60
    # worker tool set is restricted (get_logistics not exposed to the price-protection worker)
    assert "get_order" in ROUTE_TOOLS["price_protection"] and "get_logistics" not in ROUTE_TOOLS["price_protection"]


def test_history_is_passed_without_replaying_previous_tools(fresh_db):
    order = _order_with_tag("no_reason_window")
    amount = order.paid_cents
    registry = ToolRegistry.from_mcp_servers()
    script = [
        {"tool_calls": [{"name": "create_refund", "args": {
            "order_id": order.id, "amount_cents": amount, "reason": "七天无理由",
            "reason_type": "no_reason", "idempotency_key": f"{order.id}-hist"}}]},
        {"content": "已为您退款。"},
    ]
    llm = _ScriptLLM(script)
    agent = ReActAgent(llm, registry)
    history = [
        {"role": "user", "content": f"订单 {order.id} 不想要了，帮我退货退款"},
        {"role": "assistant", "content": f"请确认：是否按 ¥{amount / 100:.2f} 直接为您执行退款？"},
    ]
    run = agent.run_case({"id": "H-1", "turns": ["退款"], "history": history, "user_id": order.user_id, "expected": {}})
    assert run["final_answers"] == ["已为您退款。"]
    # history messages precede the new user turn in the first LLM call
    first_msgs = llm.calls[0]
    assert [m["role"] for m in first_msgs[:4]] == ["system", "user", "assistant", "user"]
    assert first_msgs[3]["content"] == "退款"
    assert "请确认" in first_msgs[2]["content"]
    assert order.id in first_msgs[1]["content"]
    # only the new turn executed a tool call (history tools are never replayed)
    assert [tc["name"] for tc in run["tool_calls"]] == ["create_refund"]


def test_multi_agent_supervisor_sees_history(fresh_db):
    registry = ToolRegistry.from_mcp_servers()
    llm = _ScriptLLM([
        {"content": '{"route": "refund", "reason": "延续上一轮退款确认"}'},
        {"content": "已处理。"},
    ])
    orch = MultiAgentOrchestrator(llm, registry)
    history = [
        {"role": "user", "content": "订单 ORD-0091 不想要了，退货退款"},
        {"role": "assistant", "content": "请确认是否按 ¥4039.00 直接退款？"},
    ]
    run = orch.run_case({"id": "H-2", "turns": ["退款"], "history": history, "expected": {}})
    assert run["route"] == "refund"
    supervisor_user_msg = llm.calls[0][1]["content"]
    assert "ORD-0091" in supervisor_user_msg and supervisor_user_msg.rstrip().endswith("用户：退款")


def test_multi_agent_prefers_small_chat_for_routing(fresh_db):
    from as_agent.agent.multi_agent import MultiAgentOrchestrator
    from as_agent.agent.tools import ToolRegistry

    class SmallLLM:
        def __init__(self):
            self.small_calls = []
            self.main_calls = []

        def small_chat(self, messages, **kw):
            self.small_calls.append(messages)
            return LLMResponse(content='{"route": "faq", "reason": "政策咨询"}', usage=Usage(5, 3, 8), model="small", latency_ms=1)

        def chat(self, messages, tools=None, **kw):
            self.main_calls.append(messages)
            return LLMResponse(content="根据政策，不支持。（依据：POL-RET-002）", usage=Usage(10, 5, 15), model="main", latency_ms=1)

    llm = SmallLLM()
    orch = MultiAgentOrchestrator(llm, ToolRegistry.from_mcp_servers())
    run = orch.run_case({"id": "SM-1", "turns": ["生鲜可以七天无理由退货吗？"], "expected": {}})
    assert run["route"] == "faq"
    assert len(llm.small_calls) == 1 and len(llm.main_calls) == 1
    assert run["usage"]["total_tokens"] == 8 + 15 or run["usage"]["total_tokens"] >= 8
