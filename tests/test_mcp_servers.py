import asyncio
import inspect


def _tool_names(server) -> set[str]:
    result = server.list_tools()
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    return {t.name for t in result}


def test_order_mcp_tools():
    from as_agent.mcp_servers.order_server import server

    names = _tool_names(server)
    assert {
        "get_order", "list_user_orders", "get_logistics", "get_product",
        "calc_refund_quote", "calc_price_protection_quote",
    } <= names


def test_aftersale_mcp_tools():
    from as_agent.mcp_servers.aftersale_server import server

    names = _tool_names(server)
    assert {
        "create_return", "create_refund", "create_reship", "create_exchange",
        "create_price_protection", "create_courier_ticket", "escalate_ticket",
    } <= names


def test_kb_mcp_tools():
    from as_agent.mcp_servers.kb_server import server

    names = _tool_names(server)
    assert {"search_policy", "get_policy_doc"} <= names


def test_order_mcp_tool_calls_against_seeded_db(seeded_db):
    """Smoke-test real tool calls (including JSON-serialisable output)."""
    from as_agent.mcp_servers import kb_server, order_server

    def call(server, name, **kwargs):
        result = server.call_tool(name, kwargs)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        return result

    result = call(order_server.server, "get_order", order_id="ORD-0001")
    assert result is not None

    from sqlalchemy import select

    from as_agent.db import base as db_base
    from as_agent.db.models import Order

    with db_base.session_scope() as session:
        order = next(o for o in session.scalars(select(Order)).all() if "no_reason_window" in (o.tags or []))

    quote = order_server.server.call_tool("calc_refund_quote", {"order_id": order.id, "reason_type": "no_reason"})
    if inspect.isawaitable(quote):
        quote = asyncio.run(quote)
    text = str(quote)
    assert "refund_amount" in text or "eligible" in text

    kb = kb_server.server.call_tool("search_policy", {"query": "价保周期 家电"})
    if inspect.isawaitable(kb):
        kb = asyncio.run(kb)
    assert "POL-PP-002" in str(kb)
