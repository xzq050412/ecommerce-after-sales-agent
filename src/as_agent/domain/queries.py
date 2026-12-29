"""Read-side serializers used by order-mcp.

Note: scenario tags (`tags`) are intentionally NOT exposed to the agent.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from as_agent.db.models import Order, OrderItem, PolicyDoc, Product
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


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def resolve_product(session: Session, ref: str) -> Product | None:
    """Resolve a product by SKU id first, then by exact/normalized title or unique substring."""
    ref = (ref or "").strip()
    if not ref:
        return None
    p = session.get(Product, ref)
    if p is not None:
        return p
    p = session.get(Product, ref.upper())
    if p is not None:
        return p
    needle = _norm_text(ref)
    if not needle:
        return None
    products = session.scalars(select(Product)).all()
    exact = [x for x in products if _norm_text(x.title) == needle]
    if len(exact) == 1:
        return exact[0]
    matches = [x for x in products if needle in _norm_text(x.title) or _norm_text(x.title) in needle]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        # Prefer the longest title contained in the query / closest length.
        matches.sort(key=lambda x: (abs(len(_norm_text(x.title)) - len(needle)), len(x.title)))
        return matches[0]
    # Token-subset match, e.g. "戴森 V12 吸尘器" vs "戴森无绳吸尘器 V12 Detect Slim".
    tokens = [t for t in re.split(r"[\s,，、/]+", ref) if t]
    if tokens:
        token_matches = [
            x for x in products
            if all(_norm_text(t) in _norm_text(x.title) for t in tokens)
        ]
        if token_matches:
            token_matches.sort(key=lambda x: (abs(len(_norm_text(x.title)) - len(needle)), len(x.title)))
            return token_matches[0]
    # Character-coverage fallback for queries without spaces separating keywords.
    qchars = set(needle)
    if qchars:
        scored = []
        for x in products:
            title_norm = _norm_text(x.title)
            coverage = len(qchars & set(title_norm)) / len(qchars)
            if coverage >= 0.75:
                scored.append((coverage, -abs(len(title_norm) - len(needle)), x))
        if scored:
            scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
            return scored[0][2]
    return None


def _product_policy_doc_id(session: Session, sku_id: str) -> str | None:
    """Product explanation docs use POL-PRD-<3-digit SKU number> for SKU-0001..SKU-0048."""
    parts = sku_id.split("-")
    if len(parts) != 2 or not parts[1].isdigit():
        return None
    doc_id = f"POL-PRD-{int(parts[1]):03d}"
    doc = session.get(PolicyDoc, doc_id)
    return doc.id if doc is not None else None


def get_product(session: Session, sku_id: str) -> dict | None:
    p = resolve_product(session, sku_id)
    if p is None:
        return None
    pp_days = None if p.price_protection_excluded else price_protection_days(p)
    return {
        "product_id": p.id,
        "title": p.title,
        "category": p.category,
        "description": p.description,
        "policy_doc_id": _product_policy_doc_id(session, p.id),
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
