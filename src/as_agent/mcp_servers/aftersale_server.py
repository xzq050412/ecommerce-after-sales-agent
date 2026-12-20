"""aftersale-mcp: write operations (returns, refunds, reship, exchange, price protection,
courier tickets, escalation).

All writes require an idempotency_key, are validated by the rule engine, audited, and
amounts over 5000 yuan go to `pending_approval` instead of executing automatically.

Run standalone (stdio transport):  python -m as_agent.mcp_servers.aftersale_server
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from as_agent.db.base import session_scope
from as_agent.domain import after_sale

server = MCPServer(
    "aftersale-mcp",
    instructions=(
        "写操作工具：创建退货单、退款、补发、换货、价保退款、转快递核实工单、转人工。"
        "所有写操作必须带 idempotency_key（如 'T123-refund'），且应先获得用户确认；"
        "单笔超过 5000 元会进入 pending_approval（人工审批），不会自动执行。"
    ),
)


@server.tool()
def create_return(
    order_id: str,
    item_ids: list[int] | None = None,
    reason_type: str = "no_reason",
    has_evidence: bool = False,
    note: str = "",
    idempotency_key: str = "",
) -> dict:
    """创建退货单（不立即退款）。会先用规则引擎校验是否可退。"""
    with session_scope() as session:
        return after_sale.create_return(
            session, order_id, item_ids=item_ids, reason_type=reason_type,
            has_evidence=has_evidence, note=note, idempotency_key=idempotency_key,
        )


@server.tool()
def create_refund(
    order_id: str,
    amount_cents: int,
    reason: str = "",
    reason_type: str = "no_reason",
    item_ids: list[int] | None = None,
    has_evidence: bool = False,
    idempotency_key: str = "",
) -> dict:
    """执行退款（单位：分）。金额不得超过规则报价 calc_refund_quote 的可退金额；超过 5000 元自动转人工审批。"""
    with session_scope() as session:
        return after_sale.create_refund(
            session, order_id, amount_cents, reason=reason, reason_type=reason_type,
            item_ids=item_ids, has_evidence=has_evidence, idempotency_key=idempotency_key,
        )


@server.tool()
def create_reship(
    order_id: str,
    reship_reason: str,
    item_ids: list[int] | None = None,
    has_evidence: bool = False,
    address: str = "",
    note: str = "",
    idempotency_key: str = "",
) -> dict:
    """创建免费补发。reship_reason: missing（少件，签收48h内）| damaged（破损，签收48h内且需凭证）| wrong_item（错发）| lost（快递确认丢件）。"""
    with session_scope() as session:
        return after_sale.create_reship(
            session, order_id, reship_reason, item_ids=item_ids, has_evidence=has_evidence,
            address=address, note=note, idempotency_key=idempotency_key,
        )


@server.tool()
def create_exchange(
    order_id: str,
    item_ids: list[int] | None = None,
    has_evidence: bool = True,
    note: str = "",
    idempotency_key: str = "",
) -> dict:
    """创建质量问题换货（签收 15 日内，卖家承担运费）。"""
    with session_scope() as session:
        return after_sale.create_exchange(
            session, order_id, item_ids=item_ids, has_evidence=has_evidence, note=note,
            idempotency_key=idempotency_key,
        )


@server.tool()
def create_price_protection(order_id: str, idempotency_key: str = "") -> dict:
    """执行价保退差价。金额由服务端按公式计算，不接受外部传入金额。"""
    with session_scope() as session:
        return after_sale.create_price_protection(session, order_id, idempotency_key=idempotency_key)


@server.tool()
def create_courier_ticket(order_id: str, issue_type: str, idempotency_key: str = "") -> dict:
    """登记转快递核实工单。issue_type: pickup_timeout | in_transit_stuck | lost | delivery_failed（必须与物流检测到的异常一致）。"""
    with session_scope() as session:
        return after_sale.create_courier_ticket(session, order_id, issue_type, idempotency_key=idempotency_key)


@server.tool()
def escalate_ticket(summary: str, order_id: str | None = None, reason: str = "human_handoff") -> dict:
    """转人工。必须提供工单摘要（用户诉求、已核实信息、待办事项），至少 5 个字。"""
    with session_scope() as session:
        return after_sale.escalate_ticket(session, summary, order_id=order_id, reason=reason)


if __name__ == "__main__":
    server.run(transport="stdio")
