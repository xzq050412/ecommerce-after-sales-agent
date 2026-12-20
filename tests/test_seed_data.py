from conftest import orders_with_tag
from sqlalchemy import select

from as_agent.db.models import Order, OrderItem, PolicyChunk, PolicyDoc, Product, User
from as_agent.domain.clock import next_day_start, sim_now

EXPECTED_TAGS = {
    "normal", "no_reason_window", "no_reason_edge_in", "no_reason_edge_out",
    "quality_within", "quality_expired", "fresh_no_reason", "custom_no_reason", "sealed_no_reason",
    "shipping_covered", "shipping_insurance",
    "pp_eligible_7d", "pp_eligible_30d", "pp_marker", "pp_expired", "pp_limited", "pp_gold",
    "pp_already", "pp_no_drop", "pp_has_aftersale",
    "unshipped_48h_plus", "unshipped_under_48h", "pickup_timeout", "in_transit_stuck", "lost",
    "delivery_failed", "signed_not_received", "duplicate_refund", "large_amount",
    "cancelled", "pending_payment", "partial_multi_item",
}


def test_volume_targets(session):
    assert 50 <= len(session.scalars(select(Product)).all()) <= 100
    assert len(session.scalars(select(User)).all()) == 50
    docs = session.scalars(select(PolicyDoc)).all()
    chunks = session.scalars(select(PolicyChunk)).all()
    assert 60 <= len(docs) <= 100
    assert len(chunks) > len(docs)
    orders = session.scalars(select(Order)).all()
    assert 300 <= len(orders) <= 500


def test_all_boundary_tags_present(session):
    orders = session.scalars(select(Order)).all()
    present = {tag for o in orders for tag in (o.tags or [])}
    missing = EXPECTED_TAGS - present
    assert not missing, f"missing scenario tags: {missing}"


def test_money_consistency_for_every_order(session):
    orders = session.scalars(select(Order)).all()
    for o in orders:
        items = o.items
        assert items, f"{o.id} has no items"
        assert sum(it.promo_alloc_cents for it in items) == o.promo_total_cents, o.id
        for it in items:
            assert it.after_promo_cents == it.unit_price_cents * it.qty - it.promo_alloc_cents, o.id
            assert it.after_promo_cents >= 0, o.id
        expected_paid = sum(it.after_promo_cents for it in items) + o.shipping_fee_cents - o.red_packet_cents
        assert o.paid_cents == expected_paid, o.id
        assert o.paid_cents > 0, o.id


def test_timeline_is_consistent(session):
    orders = session.scalars(select(Order)).all()
    for o in orders:
        assert o.created_at is not None
        if o.paid_at:
            assert o.paid_at >= o.created_at, o.id
        if o.shipped_at and o.paid_at:
            assert o.shipped_at >= o.paid_at, o.id
        if o.signed_at:
            assert o.shipped_at is not None and o.signed_at >= o.shipped_at, o.id
            assert o.status == "delivered", o.id


def test_boundary_windows_land_where_expected(session):
    now = sim_now()
    from datetime import timedelta

    edge_in = orders_with_tag(session, "no_reason_edge_in")[0]
    deadline_in = next_day_start(edge_in.signed_at) + timedelta(hours=168)
    assert now <= deadline_in

    edge_out = orders_with_tag(session, "no_reason_edge_out")[0]
    deadline_out = next_day_start(edge_out.signed_at) + timedelta(hours=168)
    assert now > deadline_out


def test_category_attributes(session):
    products = session.scalars(select(Product)).all()
    by_cat = {}
    for p in products:
        by_cat.setdefault(p.category, []).append(p)
    assert all(p.is_fresh for p in by_cat["生鲜"])
    assert all(p.is_custom for p in by_cat["定制"])
    assert all(p.price_protection_excluded for p in by_cat["黄金"])
    markers = {p.title: p.price_protection_days for p in products if p.price_protection_days}
    assert markers["戴森无绳吸尘器 V12 Detect Slim"] == 90
    assert markers["美的变频空调 KFR-35GW 1.5匹 挂机"] == 180

    sealed = [p for p in products if p.is_sealed]
    assert sealed and all(p.category in ("服饰", "美妆", "母婴") for p in sealed)
    assert all(p.no_reason_excluded for p in by_cat["黄金"])
    assert not any(p.no_reason_excluded for ps in by_cat.values() for p in ps if p.category != "黄金")
    no_reason_pool = [it for o in orders_with_tag(session, "no_reason_window") for it in o.items]
    assert all(not it.product.no_reason_excluded for it in no_reason_pool)


def test_order_items_reference_valid_products(session):
    for it in session.scalars(select(OrderItem)).all():
        assert it.product is not None
        assert it.qty >= 1
