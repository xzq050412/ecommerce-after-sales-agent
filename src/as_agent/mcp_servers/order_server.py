"""order-mcp: read-only tools for orders, logistics, products and rule-engine quotes.

Run standalone (stdio transport):  python -m as_agent.mcp_servers.order_server
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from as_agent.db.base import session_scope
from as_agent.domain import queries, rules

server = MCPServer(
    "order-mcp",
    instructions="只读工具：查询订单、物流、商品，以及由规则引擎计算的退款/价保报价。所有金额单位为分（cents），同时给出元（yuan）字符串。",
)


@server.tool()
def get_order(order_id: str) -> dict:
    """查询订单详情：状态、时间节点（支付/发货/签收）、商品行、促销分摊与实付金额。"""
    with session_scope() as session:
        data = queries.get_order(session, order_id)
        return data if data is not None else {"error": "order_not_found", "order_id": order_id}


@server.tool()
def list_user_orders(user_id: str, limit: int = 10) -> dict:
    """列出某个用户的最近订单（按创建时间倒序）。"""
    with session_scope() as session:
        return {"user_id": user_id, "orders": queries.list_user_orders(session, user_id, limit)}


@server.tool()
def get_logistics(order_id: str) -> dict:
    """查询订单物流轨迹，并返回规则引擎检测到的异常（未发货超48h、揽收超时72h、在途停滞5天、丢件、连续3次派送失败等）。"""
    with session_scope() as session:
        data = rules.get_logistics_summary(session, order_id)
        return data if data is not None else {"error": "order_not_found", "order_id": order_id}


@server.tool()
def get_product(sku_id: str) -> dict:
    """查询商品信息（sku_id 可传 SKU 编号如 SKU-0013，也可传商品名称/关键词如“雀巢咖啡速溶 100条”）：价格、当前促销、description（含包装清单/质保/规格）、是否生鲜/定制/拆封不适用无理由、退货运费保障标识（运费险类）、价保天数、policy_doc_id（如有商品说明文档，回答时引用该编号，如 POL-PRD-013）。"""
    with session_scope() as session:
        data = queries.get_product(session, sku_id)
        return data if data is not None else {"error": "product_not_found", "sku_id": sku_id}


@server.tool()
def calc_refund_quote(
    order_id: str,
    reason_type: str = "no_reason",
    item_ids: list[int] | None = None,
    has_evidence: bool = False,
) -> dict:
    """规则引擎计算退货/退款报价：是否可退、原因码、可退金额、运费承担方、截止时间、是否需要人工审批、需引用的政策编号。

    reason_type: no_reason（七天无理由）| quality（质量问题）| description_mismatch（描述不符）| wrong_item（发错货）。
    item_ids 为空表示整单；has_evidence 表示用户是否已提供凭证（照片/视频）。
    """
    with session_scope() as session:
        return rules.calc_refund_quote(
            session, order_id, item_ids=item_ids, reason_type=reason_type, has_evidence=has_evidence
        )


@server.tool()
def calc_price_protection_quote(order_id: str) -> dict:
    """规则引擎计算价保报价：是否可保、原因码、应退差价（按公式计算）、价保周期与截止时间、是否需人工审批、政策编号。"""
    with session_scope() as session:
        return rules.calc_price_protection_quote(session, order_id)


if __name__ == "__main__":
    server.run(transport="stdio")
