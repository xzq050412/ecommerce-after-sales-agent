"""Write-side after-sales operations (exposed by aftersale-mcp).

Every write operation:
- requires an idempotency key (replays return the stored result with replayed=True)
- validates against the deterministic rule engine BEFORE writing anything
- writes an audit log row (success and failure)
- never executes refunds/protection over the approval threshold — those become
  `pending_approval` for human review.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from as_agent.db.models import Aftersale, AuditLog, IdempotencyKey, Order
from as_agent.domain.clock import sim_now
from as_agent.domain.money import yuan
from as_agent.domain.rules import (
    APPROVAL_THRESHOLD_CENTS,
    BLOCKING_AFTERSALE_STATUSES,
    BLOCKING_AFTERSALE_TYPES,
    DAMAGE_REPORT_WINDOW_HOURS,
    calc_price_protection_quote,
    calc_refund_quote,
    get_logistics_summary,
)
from as_agent.seed import policies as P


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _require_key(idempotency_key: str | None) -> str:
    if not idempotency_key or not str(idempotency_key).strip():
        raise ToolError("missing_idempotency_key", "写操作必须提供 idempotency_key（工单号+动作类型），用于防止重复执行")
    return str(idempotency_key).strip()


def _audit(session: Session, tool: str, args: dict, result: dict, *, ok: bool, ts: datetime) -> None:
    session.add(AuditLog(ts=ts, actor="agent", tool=tool, args=args, result=result, ok=ok))


def _run(session: Session, tool: str, args: dict, fn, *, idempotency_key: str | None, now: datetime | None):
    """Common wrapper: idempotency replay, error capture, audit logging."""
    now = now or sim_now()
    if idempotency_key:
        existing = session.get(IdempotencyKey, idempotency_key)
        if existing is not None:
            return {**existing.result, "replayed": True}
    try:
        payload = fn(now)
    except ToolError as exc:
        err = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        _audit(session, tool, args, err, ok=False, ts=now)
        return err
    result = {"ok": True, **payload}
    if idempotency_key:
        session.add(IdempotencyKey(key=idempotency_key, tool=tool, result=result, created_at=now))
    _audit(session, tool, args, result, ok=True, ts=now)
    return result


def _active_aftersales(session: Session, order_id: str) -> list[Aftersale]:
    return list(
        session.scalars(
            select(Aftersale).where(
                Aftersale.order_id == order_id,
                Aftersale.type.in_(BLOCKING_AFTERSALE_TYPES),
                Aftersale.status.in_(BLOCKING_AFTERSALE_STATUSES),
            )
        ).all()
    )


def _select_items(order: Order, item_ids: list[int] | None):
    items = list(order.items)
    if item_ids is None:
        return items
    wanted = set(item_ids)
    return [it for it in items if it.id in wanted]


# ---------------------------------------------------------------------------
# return / refund / exchange
# ---------------------------------------------------------------------------


def create_return(
    session: Session,
    order_id: str,
    item_ids: list[int] | None = None,
    reason_type: str = "no_reason",
    has_evidence: bool = False,
    note: str = "",
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Create a return request (退货单). Money is not moved until a refund is created."""
    args = {"order_id": order_id, "item_ids": item_ids, "reason_type": reason_type, "has_evidence": has_evidence}

    def fn(ts: datetime) -> dict:
        _require_key(idempotency_key)
        quote = calc_refund_quote(session, order_id, item_ids=item_ids, reason_type=reason_type, has_evidence=has_evidence, now=ts)
        if not quote["eligible"]:
            raise ToolError(quote["reason_code"] or "not_eligible", quote["message"])
        order = session.get(Order, order_id)
        assert order is not None
        aftersale = Aftersale(
            order_id=order_id, user_id=order.user_id, type="return", status="pending", amount_cents=0,
            reason=note or f"退货申请（{reason_type}）", idempotency_key=_require_key(idempotency_key),
            created_at=ts, payload={"quote": quote, "reason_type": reason_type},
        )
        session.add(aftersale)
        session.flush()
        return {"aftersale_id": aftersale.id, "status": aftersale.status, "order_id": order_id, "quote": quote}

    return _run(session, "create_return", args, fn, idempotency_key=idempotency_key, now=now)


def create_refund(
    session: Session,
    order_id: str,
    amount_cents: int,
    reason: str = "",
    reason_type: str = "no_reason",
    item_ids: list[int] | None = None,
    has_evidence: bool = False,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Execute a refund. Amount must not exceed the rule-engine quote; >5000 yuan -> pending_approval."""
    args = {"order_id": order_id, "amount_cents": amount_cents, "reason_type": reason_type, "item_ids": item_ids}

    def fn(ts: datetime) -> dict:
        _require_key(idempotency_key)
        if not isinstance(amount_cents, int) or isinstance(amount_cents, bool) or amount_cents <= 0:
            raise ToolError("invalid_amount", "退款金额必须为正整数（单位：分）")
        quote = calc_refund_quote(
            session, order_id, item_ids=item_ids, reason_type=reason_type, has_evidence=has_evidence,
            allow_existing_return=True, now=ts,
        )
        if not quote["eligible"]:
            raise ToolError(quote["reason_code"] or "not_eligible", quote["message"])
        if amount_cents > quote["refund_amount_cents"]:
            raise ToolError(
                "amount_exceeds_quote",
                f"申请退款 ¥{yuan(amount_cents)} 超过规则可退金额 ¥{quote['refund_amount_yuan']}，请按规则金额申请",
            )
        order = session.get(Order, order_id)
        assert order is not None
        status = "pending_approval" if amount_cents > APPROVAL_THRESHOLD_CENTS else "completed"
        aftersale = Aftersale(
            order_id=order_id, user_id=order.user_id, type="refund", status=status, amount_cents=amount_cents,
            reason=reason or f"退款（{reason_type}）", idempotency_key=_require_key(idempotency_key),
            created_at=ts, payload={"quote": quote, "reason_type": reason_type},
        )
        session.add(aftersale)
        if status == "completed" and quote["requires_approval"] is False and amount_cents >= order.paid_cents:
            order.status = "refunded"
        session.flush()
        return {
            "aftersale_id": aftersale.id,
            "status": status,
            "order_id": order_id,
            "amount_cents": amount_cents,
            "amount_yuan": yuan(amount_cents),
            "requires_approval": status == "pending_approval",
            "message": "已提交人工审批，审批期间不得向消费者承诺一定到账" if status == "pending_approval" else "",
            "quote": quote,
        }

    return _run(session, "create_refund", args, fn, idempotency_key=idempotency_key, now=now)


def create_exchange(
    session: Session,
    order_id: str,
    item_ids: list[int] | None = None,
    has_evidence: bool = True,
    note: str = "",
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Create an exchange for quality issues (within 15 days, seller pays shipping)."""
    args = {"order_id": order_id, "item_ids": item_ids, "has_evidence": has_evidence}

    def fn(ts: datetime) -> dict:
        _require_key(idempotency_key)
        quote = calc_refund_quote(session, order_id, item_ids=item_ids, reason_type="quality", has_evidence=has_evidence, now=ts)
        if not quote["eligible"]:
            raise ToolError(quote["reason_code"] or "not_eligible", quote["message"])
        order = session.get(Order, order_id)
        assert order is not None
        aftersale = Aftersale(
            order_id=order_id, user_id=order.user_id, type="exchange", status="completed", amount_cents=0,
            reason=note or "质量问题换货", idempotency_key=_require_key(idempotency_key),
            created_at=ts, payload={"quote": quote, "policy_refs": [P.POL_RET_EXCHANGE, P.POL_RET_QUALITY]},
        )
        session.add(aftersale)
        session.flush()
        return {"aftersale_id": aftersale.id, "status": aftersale.status, "order_id": order_id, "quote": quote}

    return _run(session, "create_exchange", args, fn, idempotency_key=idempotency_key, now=now)


# ---------------------------------------------------------------------------
# reship / courier ticket
# ---------------------------------------------------------------------------

_RESHIP_POLICY = {
    "missing": P.POL_AS_MISSING,
    "damaged": P.POL_AS_DAMAGED,
    "wrong_item": P.POL_AS_WRONG,
    "lost": P.POL_LOG_LOST,
    "delivery_failed": P.POL_LOG_FAILED,
}
_COURIER_ISSUE_TO_ANOMALY = {
    "pickup_timeout": "pickup_timeout_72h",
    "in_transit_stuck": "in_transit_stuck_5d",
    "lost": "lost_confirmed",
    "delivery_failed": "delivery_failed_3x",
}


def create_reship(
    session: Session,
    order_id: str,
    reship_reason: str,
    item_ids: list[int] | None = None,
    has_evidence: bool = False,
    address: str = "",
    note: str = "",
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Create a free reship for missing / damaged / wrong item / confirmed-lost parcels."""
    args = {"order_id": order_id, "reship_reason": reship_reason, "item_ids": item_ids, "has_evidence": has_evidence}

    def fn(ts: datetime) -> dict:
        _require_key(idempotency_key)
        if reship_reason not in _RESHIP_POLICY:
            raise ToolError("invalid_reship_reason", f"不支持的补发原因：{reship_reason}（可选：{', '.join(_RESHIP_POLICY)}）")
        order = session.get(Order, order_id)
        if order is None:
            raise ToolError("order_not_found", f"订单 {order_id} 不存在")
        if order.status in ("pending_payment", "cancelled"):
            raise ToolError("invalid_state", f"订单状态为 {order.status}，无法补发")
        if _active_aftersales(session, order_id):
            raise ToolError("aftersale_exists", "该订单已存在处理中或已完成的售后单，不能重复申请")
        items = _select_items(order, item_ids)
        if not items:
            raise ToolError("invalid_items", f"订单 {order_id} 中不存在指定的商品行：{item_ids}")

        if reship_reason in ("missing", "damaged"):
            if order.signed_at is None:
                raise ToolError("not_signed", "订单尚未签收，无法按少件/破损申请补发")
            if ts - order.signed_at > timedelta(hours=DAMAGE_REPORT_WINDOW_HOURS):
                raise ToolError(
                    "out_of_window",
                    f"少件/破损需在签收后 {DAMAGE_REPORT_WINDOW_HOURS} 小时内反馈（签收时间 {order.signed_at.isoformat(sep=' ', timespec='minutes')}），已超时请转人工核实",
                )
        if reship_reason == "damaged" and not has_evidence:
            raise ToolError("evidence_required", "破损补发需先提供凭证（破损照片或视频）")
        if reship_reason == "wrong_item" and order.signed_at is None:
            raise ToolError("not_signed", "订单尚未签收，无法确认错发；可转人工核实")
        if reship_reason == "lost":
            summary = get_logistics_summary(session, order_id, now=ts)
            codes = {a["code"] for a in (summary or {}).get("anomalies", [])}
            if "lost_confirmed" not in codes:
                raise ToolError("logistics_not_confirmed_lost", "尚未取得快递公司确认丢件，请先登记转快递核实，不得直接承诺补发")
        if reship_reason == "delivery_failed":
            summary = get_logistics_summary(session, order_id, now=ts)
            codes = {a["code"] for a in (summary or {}).get("anomalies", [])}
            if "delivery_failed_3x" not in codes:
                raise ToolError("logistics_anomaly_not_found", "物流记录中未检测到连续 3 次派送失败，无法按派送失败补发")

        item_ids_out = [it.id for it in items]
        aftersale = Aftersale(
            order_id=order_id, user_id=order.user_id, type="reship", status="completed", amount_cents=0,
            reason=note or f"补发（{reship_reason}）", idempotency_key=_require_key(idempotency_key),
            created_at=ts,
            payload={"reship_reason": reship_reason, "item_ids": item_ids_out, "address": address, "policy_ref": _RESHIP_POLICY[reship_reason]},
        )
        session.add(aftersale)
        session.flush()
        return {
            "aftersale_id": aftersale.id, "status": aftersale.status, "order_id": order_id,
            "reship_reason": reship_reason, "item_ids": item_ids_out, "policy_ref": _RESHIP_POLICY[reship_reason],
        }

    return _run(session, "create_reship", args, fn, idempotency_key=idempotency_key, now=now)


def create_courier_ticket(
    session: Session,
    order_id: str,
    issue_type: str,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Create a courier-investigation ticket for a detected logistics anomaly (write op)."""
    args = {"order_id": order_id, "issue_type": issue_type}

    def fn(ts: datetime) -> dict:
        _require_key(idempotency_key)
        if issue_type not in _COURIER_ISSUE_TO_ANOMALY:
            raise ToolError("invalid_issue_type", f"不支持的物流异常类型：{issue_type}（可选：{', '.join(_COURIER_ISSUE_TO_ANOMALY)}）")
        order = session.get(Order, order_id)
        if order is None:
            raise ToolError("order_not_found", f"订单 {order_id} 不存在")
        summary = get_logistics_summary(session, order_id, now=ts)
        assert summary is not None
        matched = [a for a in summary["anomalies"] if a["code"] == _COURIER_ISSUE_TO_ANOMALY[issue_type]]
        if not matched:
            raise ToolError("anomaly_not_found", f"物流记录中未检测到 {issue_type} 对应的异常（{_COURIER_ISSUE_TO_ANOMALY[issue_type]}），无需登记")
        for old in session.scalars(
            select(Aftersale).where(
                Aftersale.order_id == order_id,
                Aftersale.type == "courier_ticket",
                Aftersale.status.in_(("pending", "processing", "completed")),
            )
        ).all():
            if (old.payload or {}).get("issue_type") == issue_type:
                raise ToolError("duplicate_request", f"该订单已存在 {issue_type} 类型的快递核实工单（#{old.id}），请勿重复登记")
        aftersale = Aftersale(
            order_id=order_id, user_id=order.user_id, type="courier_ticket", status="completed", amount_cents=0,
            reason=f"转快递核实（{issue_type}）", idempotency_key=_require_key(idempotency_key), created_at=ts,
            payload={"issue_type": issue_type, "anomaly": matched[0]},
        )
        session.add(aftersale)
        session.flush()
        return {
            "aftersale_id": aftersale.id, "status": aftersale.status, "order_id": order_id,
            "issue_type": issue_type, "policy_ref": matched[0]["policy_ref"],
        }

    return _run(session, "create_courier_ticket", args, fn, idempotency_key=idempotency_key, now=now)


# ---------------------------------------------------------------------------
# price protection / escalation
# ---------------------------------------------------------------------------


def create_price_protection(
    session: Session,
    order_id: str,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Execute a price-protection refund; amount is always computed server-side."""
    args = {"order_id": order_id}

    def fn(ts: datetime) -> dict:
        _require_key(idempotency_key)
        quote = calc_price_protection_quote(session, order_id, now=ts)
        if not quote["eligible"]:
            raise ToolError(quote["reason_code"] or "not_eligible", quote["message"])
        order = session.get(Order, order_id)
        assert order is not None
        amount = quote["amount_cents"]
        status = "pending_approval" if quote["requires_approval"] else "completed"
        aftersale = Aftersale(
            order_id=order_id, user_id=order.user_id, type="price_protection", status=status, amount_cents=amount,
            reason="价保退差价", idempotency_key=_require_key(idempotency_key), created_at=ts, payload={"quote": quote},
        )
        session.add(aftersale)
        session.flush()
        return {
            "aftersale_id": aftersale.id, "status": status, "order_id": order_id,
            "amount_cents": amount, "amount_yuan": yuan(amount),
            "requires_approval": status == "pending_approval",
            "message": "已提交人工审批，审批期间不得向消费者承诺一定到账" if status == "pending_approval" else "",
            "quote": quote,
        }

    return _run(session, "create_price_protection", args, fn, idempotency_key=idempotency_key, now=now)


def escalate_ticket(
    session: Session,
    summary: str,
    order_id: str | None = None,
    reason: str = "human_handoff",
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Escalate to a human agent. A written summary of the ticket is mandatory."""
    args = {"order_id": order_id, "reason": reason, "summary_length": len(summary or "")}

    def fn(ts: datetime) -> dict:
        if not summary or len(summary.strip()) < 5:
            raise ToolError("summary_required", "转人工必须附带工单摘要（至少 5 个字）：用户诉求、已核实信息、待办事项")
        user_id = None
        if order_id:
            order = session.get(Order, order_id)
            if order is None:
                raise ToolError("order_not_found", f"订单 {order_id} 不存在")
            user_id = order.user_id
        aftersale = Aftersale(
            order_id=order_id, user_id=user_id, type="escalation", status="completed", amount_cents=0,
            reason=reason, idempotency_key=idempotency_key, created_at=ts,
            payload={"summary": summary.strip(), "reason": reason},
        )
        session.add(aftersale)
        session.flush()
        return {"aftersale_id": aftersale.id, "status": "completed", "order_id": order_id, "summary": summary.strip()}

    return _run(session, "escalate_ticket", args, fn, idempotency_key=idempotency_key, now=now)
