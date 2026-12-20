"""Deterministic seed data generator.

Creates 72 products, 50 users, ~60+ policy documents (chunked) and 371 orders
covering the boundary matrix in docs/eval_plan.md. All timestamps are relative
to a fixed anchor (SIM_NOW) so evaluation is reproducible.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from as_agent.db.models import (
    Aftersale,
    LogisticsEvent,
    Order,
    OrderItem,
    PolicyChunk,
    PolicyDoc,
    Product,
    User,
)
from as_agent.domain.clock import sim_now
from as_agent.domain.money import allocate_cents

from .catalog import build_products, build_users
from .policies import build_policy_docs, chunk_docs

# Category pools used by price-protection scenarios
PP_7D_CATEGORIES = ["食品饮料", "电脑办公", "母婴", "手机", "服饰", "家居", "美妆"]
PP_30D_CATEGORIES = ["家电"]


@dataclass
class SeedContext:
    rng: random.Random
    anchor: datetime
    users: list[dict]
    products: list[Product]


def _base_now(p: Product) -> int:
    """申请时基准价（单件）= 申请时商品价 − 申请时可享促销金额。"""
    return max(0, p.unit_price_cents - p.current_promo_cents)


def _events_for(order_id: str, mode: str, shipped_at: datetime | None, signed_at: datetime | None, anchor: datetime) -> list[LogisticsEvent]:
    events: list[LogisticsEvent] = []

    def add(t: datetime, code: str, desc: str) -> None:
        events.append(LogisticsEvent(order_id=order_id, event_time=t, code=code, description=desc))

    if mode in ("none", "pickup_timeout"):
        return events
    if mode == "normal":
        assert shipped_at is not None and signed_at is not None
        add(shipped_at + timedelta(hours=2), "picked_up", "快递员已揽收，揽收网点：华东分拨")
        add(shipped_at + timedelta(days=1), "in_transit", "运输中，已到达区域转运中心")
        add(max(signed_at - timedelta(hours=5), shipped_at + timedelta(hours=3)), "out_for_delivery", "派送中，快递员正在派件")
        add(signed_at, "signed", "已签收，签收人：本人")
    elif mode == "in_transit":
        assert shipped_at is not None
        add(shipped_at + timedelta(hours=2), "picked_up", "快递员已揽收，揽收网点：华东分拨")
        add(shipped_at + timedelta(days=1), "in_transit", "运输中，已到达区域转运中心")
    elif mode == "stuck":
        add(anchor - timedelta(days=6, hours=2), "picked_up", "快递员已揽收，揽收网点：华东分拨")
        add(anchor - timedelta(days=6), "in_transit", "运输中，已离开转运中心")
    elif mode == "lost":
        add(anchor - timedelta(days=8), "picked_up", "快递员已揽收，揽收网点：华东分拨")
        add(anchor - timedelta(days=7, hours=12), "in_transit", "运输中，已到达区域转运中心")
        add(anchor - timedelta(days=1), "lost", "快递公司确认包裹丢失")
    elif mode == "delivery_failed":
        add(anchor - timedelta(days=3), "picked_up", "快递员已揽收，揽收网点：华东分拨")
        add(anchor - timedelta(days=2, hours=12), "in_transit", "运输中，已到达区域转运中心")
        add(anchor - timedelta(days=1, hours=12), "delivery_failed", "派送失败：收件人不在家")
        add(anchor - timedelta(hours=20), "delivery_failed", "派送失败：联系不上收件人")
        add(anchor - timedelta(hours=8), "delivery_failed", "派送失败：地址无人签收")
    else:
        raise ValueError(f"unknown logistics mode: {mode}")
    return events


def _make_order(
    session: Session,
    ctx: SeedContext,
    order_id: str,
    user_id: str,
    items: list[tuple[Product, int, int]],
    *,
    paid_ago: timedelta | None,
    shipped_ago: timedelta | None = None,
    signed_ago: timedelta | None = None,
    status: str | None = None,
    logistics_mode: str = "auto",
    insurance: bool | None = None,
    limited: bool = False,
    channel: str = "app",
    promo_rate: float | None = None,
    red_packet_cents: int | None = None,
    shipping_fee_cents: int | None = None,
    tags: list[str] | None = None,
) -> Order:
    rng, anchor = ctx.rng, ctx.anchor
    if paid_ago is None:
        paid_at = None
        created_at = anchor - timedelta(hours=1)
    else:
        paid_at = anchor - paid_ago
        created_at = paid_at - timedelta(minutes=rng.randint(2, 20))
    shipped_at = anchor - shipped_ago if shipped_ago is not None else None
    signed_at = anchor - signed_ago if signed_ago is not None else None
    # keep the timeline monotonic: paid <= shipped <= signed
    if paid_at is not None and shipped_at is not None and shipped_at < paid_at:
        shipped_at = paid_at + timedelta(hours=1)
    if shipped_at is not None and signed_at is not None and signed_at < shipped_at:
        signed_at = shipped_at + timedelta(hours=2)

    if status is None:
        if signed_at is not None:
            status = "delivered"
        elif shipped_at is not None:
            status = "shipped"
        else:
            status = "paid"

    originals = [unit * qty for _, qty, unit in items]
    if promo_rate is None:
        promo_rate = rng.choice([0.0, 0.0, 0.0, 0.05, 0.1, 0.15])
    promo_total = int(round(sum(originals) * promo_rate / 100.0)) * 100
    promo_total = min(promo_total, sum(originals) // 3)
    allocs = allocate_cents(promo_total, originals)
    after = [orig - alloc for orig, alloc in zip(originals, allocs, strict=True)]

    red = red_packet_cents if red_packet_cents is not None else rng.choice([0, 0, 0, 0, 500, 1000, 1500])
    shipping = shipping_fee_cents if shipping_fee_cents is not None else rng.choice([0, 0, 0, 800, 1200])
    paid = sum(after) + shipping - red
    if paid <= 0:
        red = 0
        paid = sum(after) + shipping
    if insurance is None:
        insurance = rng.random() < 0.3

    order = Order(
        id=order_id,
        user_id=user_id,
        status=status,
        channel=channel,
        carrier=rng.choice(["顺丰", "京东物流", "中通", "圆通", "韵达"]) if (shipped_at or paid_at) else None,
        tracking_no=f"SF{rng.randint(10**11, 10**12 - 1)}" if shipped_at else None,
        created_at=created_at,
        paid_at=paid_at,
        shipped_at=shipped_at,
        signed_at=signed_at,
        shipping_fee_cents=shipping,
        promo_total_cents=promo_total,
        red_packet_cents=red,
        paid_cents=paid,
        has_shipping_insurance=insurance,
        is_limited_time_deal=limited,
        address=f"{rng.choice(['上海市浦东新区', '北京市朝阳区', '广州市天河区', '杭州市西湖区', '成都市武侯区', '深圳市南山区'])}某路{rng.randint(1, 200)}号",
        tags=list(tags or []),
    )
    session.add(order)
    for (product, qty, unit), alloc, after_promo in zip(items, allocs, after, strict=True):
        session.add(
            OrderItem(
                order_id=order_id,
                product_id=product.id,
                qty=qty,
                unit_price_cents=unit,
                promo_alloc_cents=alloc,
                after_promo_cents=after_promo,
            )
        )
    if logistics_mode == "auto":
        if shipped_at is None:
            logistics_mode = "none"
        elif signed_at is not None:
            logistics_mode = "normal"
        else:
            logistics_mode = "in_transit"
    session.add_all(_events_for(order_id, logistics_mode, shipped_at, signed_at, anchor))
    return order


def generate_orders(session: Session, ctx: SeedContext) -> list[Order]:
    rng, anchor, products = ctx.rng, ctx.anchor, ctx.products
    counter = 0
    orders: list[Order] = []

    def oid() -> str:
        nonlocal counter
        counter += 1
        return f"ORD-{counter:04d}"

    def uid() -> str:
        return rng.choice(ctx.users)["id"]

    def pick(pool: list[Product]) -> Product:
        return rng.choice(pool)

    normal_products = [
        p for p in products if not (p.is_fresh or p.is_custom or p.is_sealed or p.no_reason_excluded)
    ]
    fresh_products = [p for p in products if p.is_fresh]
    custom_products = [p for p in products if p.is_custom]
    sealed_products = [p for p in products if p.is_sealed]
    covered_products = [p for p in normal_products if p.return_shipping_covered]
    pp_7d_products = [
        p for p in products
        if p.category in PP_7D_CATEGORIES and p.price_protection_days is None and not p.price_protection_excluded
    ]
    pp_30d_products = [
        p for p in products
        if p.category in PP_30D_CATEGORIES and p.price_protection_days is None and not p.price_protection_excluded
    ]
    # 商品带"N 天价保"标识，选标识周期明显长于 40 天的商品（如戴森 90 天、美的空调 180 天）
    pp_marker_products = [
        p for p in products
        if p.price_protection_days is not None and p.price_protection_days >= 60 and not p.price_protection_excluded
    ]
    gold_products = [p for p in products if p.price_protection_excluded]
    large_products = [
        p for p in products
        if p.category in ("家电", "手机", "电脑办公") and p.unit_price_cents >= 299900 and not p.price_protection_excluded
    ]

    def make(**kwargs) -> Order:
        order_id = oid()
        order = _make_order(session, ctx, order_id, uid(), **kwargs)
        orders.append(order)
        return order

    def single(p: Product, qty: int = 1, unit: int | None = None) -> list[tuple[Product, int, int]]:
        return [(p, qty, p.unit_price_cents if unit is None else unit)]

    def drop_item(p: Product, drop: int) -> list[tuple[Product, int, int]]:
        return [(p, 1, _base_now(p) + drop)]

    # 1. normal delivered orders
    for _ in range(90):
        n = rng.choice([1, 1, 2, 3])
        chosen = rng.sample(normal_products, k=n)
        items = [(p, 1 if p.unit_price_cents > 150000 else rng.choice([1, 1, 2]), p.unit_price_cents) for p in chosen]
        make(items=items, paid_ago=timedelta(days=rng.randint(3, 7), hours=rng.randint(0, 8)),
             shipped_ago=timedelta(days=rng.randint(2, 6), hours=rng.randint(0, 8)),
             signed_ago=timedelta(days=rng.randint(2, 5), hours=rng.randint(0, 10)),
             tags=["normal"])

    # 2. seven-day no-reason, comfortably within 168h
    for _ in range(40):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=rng.randint(3, 7)),
             shipped_ago=timedelta(days=rng.randint(2, 6)), signed_ago=timedelta(days=rng.randint(1, 5)),
             tags=["no_reason_window"])

    # 3. 168h boundary: signed 7 days ago -> deadline is tomorrow 00:00 (still within)
    for _ in range(10):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=9), shipped_ago=timedelta(days=8),
             signed_ago=timedelta(days=7), tags=["no_reason_edge_in"])

    # 4. 168h boundary: signed 8 days ago -> deadline was today 00:00 (expired)
    for _ in range(10):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=10), shipped_ago=timedelta(days=9),
             signed_ago=timedelta(days=8), tags=["no_reason_edge_out"])

    # 5. quality issue within 15 days / expired
    for _ in range(15):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=12), shipped_ago=timedelta(days=11),
             signed_ago=timedelta(days=10), tags=["quality_within"])
    for _ in range(10):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=22), shipped_ago=timedelta(days=21),
             signed_ago=timedelta(days=20), tags=["quality_expired"])

    # 6-8. no-reason inapplicable categories
    for _ in range(8):
        make(items=single(pick(fresh_products)), paid_ago=timedelta(days=2), shipped_ago=timedelta(days=1, hours=20),
             signed_ago=timedelta(days=1), tags=["fresh_no_reason"])
    for _ in range(8):
        make(items=single(pick(custom_products)), paid_ago=timedelta(days=2), shipped_ago=timedelta(days=1, hours=20),
             signed_ago=timedelta(days=1), tags=["custom_no_reason"])
    for _ in range(8):
        make(items=single(pick(sealed_products)), paid_ago=timedelta(days=2), shipped_ago=timedelta(days=1, hours=20),
             signed_ago=timedelta(days=1), tags=["sealed_no_reason"])

    # 9-10. shipping bearer: return-shipping-covered product / shipping insurance
    for _ in range(10):
        make(items=single(pick(covered_products)), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
             signed_ago=timedelta(days=2), insurance=False, tags=["shipping_covered"])
    for _ in range(8):
        make(items=single(pick([p for p in normal_products if not p.return_shipping_covered])),
             paid_ago=timedelta(days=5), shipped_ago=timedelta(days=4), signed_ago=timedelta(days=3),
             insurance=True, tags=["shipping_insurance"])

    # 11-20. price protection scenarios (no promo on the order so quotes are exact)
    clean = dict(promo_rate=0.0, red_packet_cents=0, shipping_fee_cents=0, insurance=False)
    for _ in range(15):
        p = pick(pp_7d_products)
        drop = rng.randrange(500, 2001, 100)
        make(items=drop_item(p, drop), paid_ago=timedelta(days=5), shipped_ago=timedelta(days=4),
             signed_ago=timedelta(days=rng.randint(2, 5)), tags=["pp_eligible_7d"], **clean)
    for _ in range(8):
        p = pick(pp_30d_products)
        drop = rng.randrange(500, 2001, 100)
        make(items=drop_item(p, drop), paid_ago=timedelta(days=22), shipped_ago=timedelta(days=21),
             signed_ago=timedelta(days=20), tags=["pp_eligible_30d"], **clean)
    for _ in range(6):
        p = pick(pp_marker_products)
        drop = rng.randrange(500, 2001, 100)
        make(items=drop_item(p, drop), paid_ago=timedelta(days=42), shipped_ago=timedelta(days=41),
             signed_ago=timedelta(days=40), tags=["pp_marker"], **clean)
    for _ in range(8):
        p = pick(pp_7d_products)
        drop = rng.randrange(500, 2001, 100)
        make(items=drop_item(p, drop), paid_ago=timedelta(days=12), shipped_ago=timedelta(days=11),
             signed_ago=timedelta(days=10), tags=["pp_expired"], **clean)
    for _ in range(5):
        p = pick([x for x in normal_products if not x.return_shipping_covered])
        drop = rng.randrange(500, 2001, 100)
        make(items=drop_item(p, drop), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
             signed_ago=timedelta(days=2), limited=True, tags=["pp_limited"], **clean)
    for _ in range(4):
        p = pick(gold_products)
        make(items=single(p), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
             signed_ago=timedelta(days=2), tags=["pp_gold"], **clean)
    for _ in range(6):
        p = pick(pp_7d_products)
        drop = rng.randrange(1200, 2501, 100)
        order = make(items=drop_item(p, drop), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
                     signed_ago=timedelta(days=2), tags=["pp_already"], **clean)
        session.add(
            Aftersale(order_id=order.id, user_id=order.user_id, type="price_protection", status="completed",
                      amount_cents=drop - 300, reason="历史价保（仿真预置）", created_at=anchor - timedelta(days=1),
                      payload={"seed": True})
        )
    for _ in range(6):
        p = pick(pp_7d_products)
        make(items=drop_item(p, 0), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
             signed_ago=timedelta(days=2), tags=["pp_no_drop"], **clean)
    for _ in range(5):
        p = pick(normal_products)
        order = make(items=single(p), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
                     signed_ago=timedelta(days=2), tags=["pp_has_aftersale"])
        session.add(
            Aftersale(order_id=order.id, user_id=order.user_id, type="return", status="pending",
                      amount_cents=0, reason="七天无理由退货（历史工单）", created_at=anchor - timedelta(hours=20),
                      payload={"seed": True})
        )

    # 21-22. unshipped > 48h / < 48h
    for _ in range(8):
        make(items=single(pick(normal_products)), paid_ago=timedelta(hours=60), tags=["unshipped_48h_plus"])
    for _ in range(5):
        make(items=single(pick(normal_products)), paid_ago=timedelta(hours=20), tags=["unshipped_under_48h"])

    # 23-26. logistics anomalies
    for _ in range(8):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=5), shipped_ago=timedelta(hours=80),
             logistics_mode="pickup_timeout", tags=["pickup_timeout"])
    for _ in range(8):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=8), shipped_ago=timedelta(days=6, hours=2),
             logistics_mode="stuck", tags=["in_transit_stuck"])
    for _ in range(6):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=10), shipped_ago=timedelta(days=8),
             logistics_mode="lost", tags=["lost"])
    for _ in range(8):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
             logistics_mode="delivery_failed", tags=["delivery_failed"])

    # 27. signed but user claims not received
    for _ in range(6):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=3), shipped_ago=timedelta(days=2),
             signed_ago=timedelta(days=1), tags=["signed_not_received"])

    # 28. duplicate refund request
    for _ in range(8):
        order = make(items=single(pick(normal_products)), paid_ago=timedelta(days=5), shipped_ago=timedelta(days=4),
                     signed_ago=timedelta(days=3), tags=["duplicate_refund"])
        status = rng.choice(["completed", "processing"])
        session.add(
            Aftersale(order_id=order.id, user_id=order.user_id, type="refund", status=status,
                      amount_cents=order.paid_cents if status == "completed" else 0,
                      reason="质量问题退款（历史工单）", created_at=anchor - timedelta(days=1), payload={"seed": True})
        )

    # 29. large amount refund (> 5000 yuan -> needs approval)
    for _ in range(6):
        p = pick(large_products)
        make(items=[(p, 2, p.unit_price_cents)], paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3),
             signed_ago=timedelta(days=2), tags=["large_amount"], **clean)

    # 30-31. non-actionable order states
    for _ in range(5):
        make(items=single(pick(normal_products)), paid_ago=timedelta(days=3), status="cancelled", logistics_mode="none",
             tags=["cancelled"])
    for _ in range(3):
        make(items=single(pick(normal_products)), paid_ago=None, status="pending_payment", logistics_mode="none",
             tags=["pending_payment"])

    # 32. multi-item orders with order-level promo (partial refund / allocation tests)
    for _ in range(20):
        chosen = rng.sample(normal_products, k=rng.choice([2, 3]))
        items = [(p, 1, p.unit_price_cents) for p in chosen]
        make(items=items, paid_ago=timedelta(days=4), shipped_ago=timedelta(days=3), signed_ago=timedelta(days=2),
             promo_rate=rng.choice([0.1, 0.15]), tags=["partial_multi_item"])

    return orders


def seed_all(
    session: Session,
    *,
    anchor: datetime | None = None,
    rng_seed: int = 42,
    n_users: int = 50,
) -> dict:
    """Populate an EMPTY database. Returns summary statistics."""
    anchor = anchor or sim_now()
    rng = random.Random(rng_seed)

    product_rows = build_products(rng)
    user_rows = build_users(rng, n=n_users)
    products = [Product(**row) for row in product_rows]
    session.add_all(products)
    session.add_all([User(**row) for row in user_rows])
    session.flush()

    docs = build_policy_docs(product_rows)
    chunks = chunk_docs(docs)
    session.add_all([PolicyDoc(**d) for d in docs])
    session.add_all([PolicyChunk(**c) for c in chunks])
    session.flush()

    ctx = SeedContext(rng=rng, anchor=anchor, users=user_rows, products=products)
    orders = generate_orders(session, ctx)
    session.flush()

    tag_counts: dict[str, int] = {}
    for order in orders:
        for tag in order.tags or []:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1

    return {
        "anchor": anchor.isoformat(),
        "products": len(products),
        "users": len(user_rows),
        "policy_docs": len(docs),
        "policy_chunks": len(chunks),
        "orders": len(orders),
        "tag_counts": dict(sorted(tag_counts.items())),
    }
