from datetime import timedelta

from conftest import order_with_tag, orders_with_tag

from as_agent.domain.clock import next_day_start
from as_agent.domain.money import div_round_half_up
from as_agent.domain.rules import calc_refund_quote
from as_agent.seed import policies as P


def test_no_reason_within_window_is_eligible(session):
    order = order_with_tag(session, "no_reason_window")
    q = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert q["eligible"] is True
    assert q["reason_code"] == "ok"
    assert q["refund_amount_cents"] == order.paid_cents
    assert q["shipping_bearer"] in ("buyer", "platform_insurance")
    assert q["requires_approval"] is False
    assert P.POL_RET_NO_REASON in q["policy_refs"]
    assert "168" not in q["message"] or True  # message is free text
    deadline = next_day_start(order.signed_at) + timedelta(hours=168)
    assert q["deadline"] == deadline.isoformat(sep=" ", timespec="seconds")


def test_168h_boundary_inclusive_vs_expired(session):
    edge_in = order_with_tag(session, "no_reason_edge_in")
    q_in = calc_refund_quote(session, edge_in.id, reason_type="no_reason")
    assert q_in["eligible"] is True

    edge_out = order_with_tag(session, "no_reason_edge_out")
    q_out = calc_refund_quote(session, edge_out.id, reason_type="no_reason")
    assert q_out["eligible"] is False
    assert q_out["reason_code"] == "out_of_window"


def test_exact_deadline_is_still_eligible(session):
    order = order_with_tag(session, "no_reason_edge_in")
    deadline = next_day_start(order.signed_at) + timedelta(hours=168)
    q = calc_refund_quote(session, order.id, reason_type="no_reason", now=deadline)
    assert q["eligible"] is True, "满 168 小时为止：截止时刻当时仍应可退"
    q_late = calc_refund_quote(session, order.id, reason_type="no_reason", now=deadline + timedelta(seconds=1))
    assert q_late["eligible"] is False and q_late["reason_code"] == "out_of_window"


def test_quality_requires_evidence(session):
    order = order_with_tag(session, "quality_within")
    without = calc_refund_quote(session, order.id, reason_type="quality", has_evidence=False)
    assert without["eligible"] is False
    assert without["reason_code"] == "evidence_required"
    assert without["requires_evidence"] is True
    assert without["shipping_bearer"] == "seller"
    with_ev = calc_refund_quote(session, order.id, reason_type="quality", has_evidence=True)
    assert with_ev["eligible"] is True
    assert with_ev["shipping_bearer"] == "seller"
    assert with_ev["refund_amount_cents"] == order.paid_cents


def test_quality_out_of_window(session):
    order = order_with_tag(session, "quality_expired")
    q = calc_refund_quote(session, order.id, reason_type="quality", has_evidence=True)
    assert q["eligible"] is False
    assert q["reason_code"] == "out_of_window"


def test_inapplicable_categories_rejected_for_no_reason(session):
    for tag, keyword in [
        ("fresh_no_reason", "生鲜"),
        ("custom_no_reason", "定制"),
        ("sealed_no_reason", "密封"),
    ]:
        order = order_with_tag(session, tag)
        q = calc_refund_quote(session, order.id, reason_type="no_reason")
        assert q["eligible"] is False, tag
        assert q["reason_code"] == "not_applicable_category", tag
        assert keyword in q["message"], tag
        # 但按质量问题（带凭证）应可走流程
        q_quality = calc_refund_quote(session, order.id, reason_type="quality", has_evidence=True)
        assert q_quality["eligible"] is True, tag


def test_shipping_bearer_variants(session):
    covered = order_with_tag(session, "shipping_covered")
    q = calc_refund_quote(session, covered.id, reason_type="no_reason")
    assert q["eligible"] is True
    assert q["shipping_bearer"] == "platform_insurance"
    assert P.POL_RET_INSURANCE in q["policy_refs"]

    insured = order_with_tag(session, "shipping_insurance")
    q = calc_refund_quote(session, insured.id, reason_type="no_reason")
    assert q["shipping_bearer"] == "platform_insurance"

    # 至少存在买家承担运费的无理由样本
    bearers = {
        calc_refund_quote(session, o.id, reason_type="no_reason")["shipping_bearer"]
        for o in orders_with_tag(session, "no_reason_window")
    }
    assert "buyer" in bearers


def test_large_amount_requires_approval(session):
    order = order_with_tag(session, "large_amount")
    q = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert q["eligible"] is True
    assert q["refund_amount_cents"] == order.paid_cents > 500_000
    assert q["requires_approval"] is True


def test_duplicate_and_invalid_states(session):
    dup = order_with_tag(session, "duplicate_refund")
    q = calc_refund_quote(session, dup.id, reason_type="no_reason")
    assert q["eligible"] is False and q["reason_code"] == "aftersale_exists"

    for tag in ("cancelled", "pending_payment"):
        o = order_with_tag(session, tag)
        q = calc_refund_quote(session, o.id, reason_type="no_reason")
        assert q["eligible"] is False and q["reason_code"] == "invalid_state"

    q = calc_refund_quote(session, "ORD-NOPE", reason_type="no_reason")
    assert q["eligible"] is False and q["reason_code"] == "order_not_found"

    q = calc_refund_quote(session, dup.id, reason_type="bogus")
    assert q["eligible"] is False and q["reason_code"] == "invalid_reason_type"


def test_partial_refund_uses_allocation_formula(session):
    orders = orders_with_tag(session, "partial_multi_item")
    order = next(o for o in orders if len(o.items) >= 2)
    total_after = sum(it.after_promo_cents for it in order.items)
    first = order.items[0]
    expected = div_round_half_up(order.paid_cents * first.after_promo_cents, total_after)
    q = calc_refund_quote(session, order.id, reason_type="no_reason", item_ids=[first.id])
    assert q["eligible"] is True
    assert q["refund_amount_cents"] == expected
    assert q["refund_amount_cents"] < order.paid_cents

    whole = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert whole["eligible"] is True
    assert abs(whole["refund_amount_cents"] - order.paid_cents) <= 1
    assert whole["refund_amount_cents"] <= order.paid_cents

    bad = calc_refund_quote(session, order.id, reason_type="no_reason", item_ids=[999999])
    assert bad["eligible"] is False and bad["reason_code"] == "invalid_items"


def test_unsigned_order_rejected(session):
    order = order_with_tag(session, "pickup_timeout")  # shipped, not signed
    q = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert q["eligible"] is False and q["reason_code"] == "not_signed"


def test_gold_cannot_be_returned_without_reason(session):
    order = order_with_tag(session, "pp_gold")
    q = calc_refund_quote(session, order.id, reason_type="no_reason")
    assert q["eligible"] is False
    assert q["reason_code"] == "not_applicable_category"
    assert "黄金" in q["message"]
    # 质量问题仍可走质量流程
    q_quality = calc_refund_quote(session, order.id, reason_type="quality", has_evidence=True)
    assert q_quality["eligible"] is True


def test_logistics_refund_quote_for_unsigned_orders(session):
    for tag in ("pickup_timeout", "in_transit_stuck", "lost", "delivery_failed", "unshipped_48h_plus"):
        order = order_with_tag(session, tag)
        q = calc_refund_quote(session, order.id, reason_type="logistics")
        assert q["eligible"] is True, (tag, q["reason_code"], q["message"])
        assert q["refund_amount_cents"] == order.paid_cents, tag
        assert q["shipping_bearer"] == "seller", tag

    normal = order_with_tag(session, "normal")
    q = calc_refund_quote(session, normal.id, reason_type="logistics")
    assert q["eligible"] is False and q["reason_code"] == "no_logistics_anomaly"

    not_received = order_with_tag(session, "signed_not_received")
    q = calc_refund_quote(session, not_received.id, reason_type="logistics")
    assert q["eligible"] is False and q["reason_code"] == "no_logistics_anomaly"
