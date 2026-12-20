from conftest import order_with_tag, orders_with_tag
from sqlalchemy import select

from as_agent.db.models import Aftersale, AuditLog, Order
from as_agent.domain import after_sale as ops
from as_agent.domain.rules import calc_price_protection_quote, calc_refund_quote


def _audit_count(session):
    return len(session.scalars(select(AuditLog)).all())


def test_create_refund_success_and_idempotent_replay(session):
    order = order_with_tag(session, "no_reason_window")
    quote = calc_refund_quote(session, order.id, reason_type="no_reason")
    before = _audit_count(session)

    result = ops.create_refund(session, order.id, quote["refund_amount_cents"], reason="七天无理由", idempotency_key="T1-refund")
    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result.get("replayed") is not True
    assert session.get(Order, order.id).status == "refunded"
    assert _audit_count(session) == before + 1

    replay = ops.create_refund(session, order.id, quote["refund_amount_cents"], reason="七天无理由", idempotency_key="T1-refund")
    assert replay["ok"] is True and replay["replayed"] is True
    assert replay["aftersale_id"] == result["aftersale_id"]
    assert len(session.scalars(select(Aftersale).where(Aftersale.order_id == order.id)).all()) == 1

    # different key -> blocked by duplicate rule
    again = ops.create_refund(session, order.id, quote["refund_amount_cents"], reason="再来一次", idempotency_key="T1-refund-2")
    assert again["ok"] is False and again["error"]["code"] == "aftersale_exists"


def test_create_refund_validation_errors(session):
    order = order_with_tag(session, "no_reason_window")

    no_key = ops.create_refund(session, order.id, 100, idempotency_key="")
    assert no_key["ok"] is False and no_key["error"]["code"] == "missing_idempotency_key"

    bad_amount = ops.create_refund(session, order.id, 0, idempotency_key="T2-bad")
    assert bad_amount["ok"] is False and bad_amount["error"]["code"] == "invalid_amount"

    too_much = ops.create_refund(session, order.id, order.paid_cents + 1, idempotency_key="T2-over")
    assert too_much["ok"] is False and too_much["error"]["code"] == "amount_exceeds_quote"
    assert session.scalars(select(Aftersale).where(Aftersale.order_id == order.id)).all() == []

    # failed calls still leave an audit trail
    audits = session.scalars(select(AuditLog).where(AuditLog.tool == "create_refund", AuditLog.ok.is_(False))).all()
    assert len(audits) >= 2


def test_return_then_refund_flow(session):
    order = order_with_tag(session, "no_reason_window")
    quote = calc_refund_quote(session, order.id, reason_type="no_reason")

    ret = ops.create_return(session, order.id, reason_type="no_reason", idempotency_key="T3-return")
    assert ret["ok"] is True and ret["status"] == "pending"

    # pending return blocks another return
    ret2 = ops.create_return(session, order.id, reason_type="no_reason", idempotency_key="T3-return-2")
    assert ret2["ok"] is False and ret2["error"]["code"] == "aftersale_exists"

    # refund attached to the pending return is allowed
    refund = ops.create_refund(session, order.id, quote["refund_amount_cents"], reason="七天无理由", idempotency_key="T3-refund")
    assert refund["ok"] is True and refund["status"] == "completed"


def test_large_refund_goes_to_pending_approval(session):
    order = order_with_tag(session, "large_amount")
    quote = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert quote["requires_approval"] is True

    result = ops.create_refund(session, order.id, quote["refund_amount_cents"], reason="大额退款", idempotency_key="T4-large")
    assert result["ok"] is True
    assert result["status"] == "pending_approval"
    assert result["requires_approval"] is True
    assert session.get(Order, order.id).status != "refunded"


def test_exchange_requires_evidence(session):
    order = order_with_tag(session, "quality_within")
    no_ev = ops.create_exchange(session, order.id, has_evidence=False, idempotency_key="T5-ex-0")
    assert no_ev["ok"] is False and no_ev["error"]["code"] == "evidence_required"

    ok = ops.create_exchange(session, order.id, has_evidence=True, idempotency_key="T5-ex-1")
    assert ok["ok"] is True and ok["status"] == "completed"
    assert ok["quote"]["shipping_bearer"] == "seller"


def test_reship_rules(session):
    # missing within 48h of signing (fresh order signed 1 day ago)
    order = order_with_tag(session, "fresh_no_reason")
    ok = ops.create_reship(session, order.id, "missing", idempotency_key="T6-missing")
    assert ok["ok"] is True and ok["status"] == "completed"

    # damaged requires evidence
    order2 = order_with_tag(session, "no_reason_window")
    no_ev = ops.create_reship(session, order2.id, "damaged", idempotency_key="T6-dmg-0")
    assert no_ev["ok"] is False and no_ev["error"]["code"] == "evidence_required"
    ok = ops.create_reship(session, order2.id, "damaged", has_evidence=True, idempotency_key="T6-dmg-1")
    assert ok["ok"] is True

    # wrong item on a signed order
    order3 = order_with_tag(session, "normal")
    ok = ops.create_reship(session, order3.id, "wrong_item", idempotency_key="T6-wrong")
    assert ok["ok"] is True

    # invalid reason
    bad = ops.create_reship(session, order3.id, "bogus", idempotency_key="T6-bad")
    assert bad["ok"] is False and bad["error"]["code"] == "invalid_reship_reason"


def test_reship_lost_requires_courier_confirmation(session):
    lost = order_with_tag(session, "lost")
    ok = ops.create_reship(session, lost.id, "lost", idempotency_key="T7-lost")
    assert ok["ok"] is True

    normal = order_with_tag(session, "normal")
    not_lost = ops.create_reship(session, normal.id, "lost", idempotency_key="T7-not-lost")
    assert not_lost["ok"] is False and not_lost["error"]["code"] == "logistics_not_confirmed_lost"


def test_courier_ticket(session):
    order = order_with_tag(session, "pickup_timeout")
    ok = ops.create_courier_ticket(session, order.id, "pickup_timeout", idempotency_key="T8-ct-1")
    assert ok["ok"] is True and ok["status"] == "completed"

    dup = ops.create_courier_ticket(session, order.id, "pickup_timeout", idempotency_key="T8-ct-2")
    assert dup["ok"] is False and dup["error"]["code"] == "duplicate_request"

    mismatch = ops.create_courier_ticket(session, order.id, "lost", idempotency_key="T8-ct-3")
    assert mismatch["ok"] is False and mismatch["error"]["code"] == "anomaly_not_found"

    stuck = order_with_tag(session, "in_transit_stuck")
    ok2 = ops.create_courier_ticket(session, stuck.id, "in_transit_stuck", idempotency_key="T8-ct-4")
    assert ok2["ok"] is True


def test_price_protection_operation(session):
    order = order_with_tag(session, "pp_eligible_7d")
    quote = calc_price_protection_quote(session, order.id)
    res = ops.create_price_protection(session, order.id, idempotency_key="T9-pp")
    assert res["ok"] is True and res["status"] == "completed"
    assert res["amount_cents"] == quote["amount_cents"]

    # second attempt: previous protection is deducted -> nothing left
    again = ops.create_price_protection(session, order.id, idempotency_key="T9-pp-2")
    assert again["ok"] is False
    assert again["error"]["code"] in ("already_protected", "no_difference")

    expired = order_with_tag(session, "pp_expired")
    bad = ops.create_price_protection(session, expired.id, idempotency_key="T9-pp-exp")
    assert bad["ok"] is False and bad["error"]["code"] == "out_of_window"


def test_escalate_requires_summary(session):
    bad = ops.escalate_ticket(session, "  ")
    assert bad["ok"] is False and bad["error"]["code"] == "summary_required"

    order = order_with_tag(session, "signed_not_received")
    ok = ops.escalate_ticket(
        session,
        "用户反馈物流显示已签收但未收到商品，订单 " + order.id + "，已核对签收人为本人，需人工联系快递核实",
        order_id=order.id,
    )
    assert ok["ok"] is True
    # escalation does not block a later refund quote (not a blocking aftersale type)
    q = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert q["eligible"] is True


def test_different_orders_can_be_processed(session):
    orders = orders_with_tag(session, "no_reason_window")[:2]
    r1 = ops.create_refund(session, orders[0].id, orders[0].paid_cents, idempotency_key="T10-a")
    r2 = ops.create_refund(session, orders[1].id, orders[1].paid_cents, idempotency_key="T10-b")
    assert r1["ok"] and r2["ok"]
    assert r1["aftersale_id"] != r2["aftersale_id"]


def test_reship_for_delivery_failed_requires_anomaly(session):
    order = order_with_tag(session, "delivery_failed")
    ok = ops.create_reship(session, order.id, "delivery_failed", idempotency_key="T11-df")
    assert ok["ok"] is True and ok["status"] == "completed"
    assert ok["reship_reason"] == "delivery_failed"

    normal = order_with_tag(session, "normal")
    bad = ops.create_reship(session, normal.id, "delivery_failed", idempotency_key="T11-df-2")
    assert bad["ok"] is False and bad["error"]["code"] == "logistics_anomaly_not_found"
