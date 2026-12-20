"""Read-side serializers used by order-mcp.

Note: scenario tags (`tags`) are intentionally NOT exposed to the agent.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from as_agent.db.models import Order, OrderItem, Product
from as_agent.domain.money import yuan
from as_agent.domain.rules import price_protection_days


def _iso(dt) -> str | None:
    return dt.isoformat(sep=" ", timespec="seconds") if dt else None


def _item_dict(it: OrderItem) -> dict:
    p = it.product
    return {
        "item_id": it.id,
        "product_id": it.product_id,
        "title": p.title,
        "category": p.category,
        "qty": it.qty,
        "unit_price_cents": it.unit_price_cents,
        "unit_price_yuan": yuan(it.unit_price_cents),
        "promo_alloc_cents": it.promo_alloc_cents,
        "after_promo_cents": it.after_promo_cents,
        "after_promo_yuan": yuan(it.after_promo_cents),
    }


def get_order(session: Session, order_id: str) -> dict | None:
    order = session.get(Order, order_id)
    if order is None:
        return None
    return {
        "order_id": order.id,
        "user_id": order.user_id,
        "status": order.status,
        "channel": order.channel,
        "carrier": order.carrier,
        "tracking_no": order.tracking_no,
        "created_at": _iso(order.created_at),
        "paid_at": _iso(order.paid_at),
        "shipped_at": _iso(order.shipped_at),
        "signed_at": _iso(order.signed_at),
        "shipping_fee_cents": order.shipping_fee_cents,
        "promo_total_cents": order.promo_total_cents,
        "red_packet_cents": order.red_packet_cents,
        "paid_cents": order.paid_cents,
        "paid_yuan": yuan(order.paid_cents),
        "has_shipping_insurance": order.has_shipping_insurance,
        "is_limited_time_deal": order.is_limited_time_deal,
        "address": order.address,
        "items": [_item_dict(it) for it in order.items],
    }


def list_user_orders(session: Session, user_id: str, limit: int = 10) -> list[dict]:
    limit = max(1, min(int(limit), 50))
    rows = session.scalars(
        select(Order).where(Order.user_id == user_id).order_by(Order.created_at.desc()).limit(limit)
    ).all()
    return [
        {
            "order_id": o.id,
            "status": o.status,
            "created_at": _iso(o.created_at),
            "signed_at": _iso(o.signed_at),
            "paid_cents": o.paid_cents,
            "paid_yuan": yuan(o.paid_cents),
            "items": [{"title": it.product.title, "qty": it.qty} for it in o.items],
        }
        for o in rows
    ]


def get_product(session: Session, sku_id: str) -> dict | None:
    p = session.get(Product, sku_id)
    if p is None:
        return None
    pp_days = None if p.price_protection_excluded else price_protection_days(p)
    return {
        "product_id": p.id,
        "title": p.title,
        "category": p.category,
        "description": p.description,
        "unit_price_cents": p.unit_price_cents,
        "unit_price_yuan": yuan(p.unit_price_cents),
        "current_promo_cents": p.current_promo_cents,
        "current_base_price_cents": max(0, p.unit_price_cents - p.current_promo_cents),
        "current_base_price_yuan": yuan(max(0, p.unit_price_cents - p.current_promo_cents)),
        "is_fresh": p.is_fresh,
        "is_custom": p.is_custom,
        "is_sealed": p.is_sealed,
        "return_shipping_covered": p.return_shipping_covered,
        "price_protection_days": pp_days,
        "price_protection_excluded": p.price_protection_excluded,
        "stock": p.stock,
    }
