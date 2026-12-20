"""Deterministic after-sales rule engine.

Implements docs/scope.md v0.3:
- refund / return eligibility quotes (7-day no-reason 168h window, quality 15 days,
  48h evidence rules, shipping bearer, refund amount by allocation formula)
- price-protection quote (JD-style formula, category periods, exclusions, repeats)
- logistics anomaly detection (unshipped 48h, pickup timeout 72h, stuck 5 days, etc.)

The LLM never computes money itself — it calls these functions and explains results.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from as_agent.db.models import Aftersale, Order, Product
from as_agent.domain.clock import next_day_start, sim_now
from as_agent.domain.money import div_round_half_up, yuan
from as_agent.seed import policies as P

APPROVAL_THRESHOLD_CENTS = 500_000  # 单笔 > 5000 元进入人工审批
NO_REASON_WINDOW_HOURS = 168
QUALITY_WINDOW_HOURS = 15 * 24
DAMAGE_REPORT_WINDOW_HOURS = 48
UNSHIPPED_TIMEOUT_HOURS = 48
PICKUP_TIMEOUT_HOURS = 72
IN_TRANSIT_STUCK_HOURS = 5 * 24
DELIVERY_FAILED_COUNT = 3
DEFAULT_PRICE_PROTECTION_DAYS = 7
CATEGORY_PRICE_PROTECTION_DAYS = {"家电": 30}

QUALITY_REASONS = {"quality", "description_mismatch", "wrong_item"}
VALID_REFUND_REASONS = {"no_reason", "logistics"} | QUALITY_REASONS
BLOCKING_AFTERSALE_TYPES = ("return", "refund", "exchange", "reship")
BLOCKING_AFTERSALE_STATUSES = ("pending", "processing", "completed", "pending_approval")
PROTECTION_COUNTED_STATUSES = ("processing", "completed", "pending_approval")


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(sep=" ", timespec="seconds") if dt else None


def _active_aftersales(session: Session, order_id: str, types: tuple[str, ...] = BLOCKING_AFTERSALE_TYPES) -> list[Aftersale]:
    return list(
        session.scalars(
            select(Aftersale).where(
                Aftersale.order_id == order_id,
                Aftersale.type.in_(types),
                Aftersale.status.in_(BLOCKING_AFTERSALE_STATUSES),
            )
        ).all()
    )


# ---------------------------------------------------------------------------
# Refund / return quote
# ---------------------------------------------------------------------------


def calc_refund_quote(
    session: Session,
    order_id: str,
    *,
    item_ids: list[int] | None = None,
    reason_type: str = "no_reason",
    has_evidence: bool = False,
    allow_existing_return: bool = False,
    now: datetime | None = None,
) -> dict:
    """Quote a return/refund: eligibility, refund amount, shipping bearer, deadline.

    `allow_existing_return=True` is used when executing a refund attached to an
    already-created (pending) return request; refunds/exchanges/reships still block.
    """
    now = now or sim_now()
    quote: dict = {
        "order_id": order_id,
        "reason_type": reason_type,
        "eligible": False,
        "reason_code": "",
        "message": "",
        "policy_refs": [],
        "refund_amount_cents": 0,
        "refund_amount_yuan": "0.00",
        "shipping_bearer": "none",
        "requires_evidence": False,
        "evidence_provided": bool(has_evidence),
        "requires_approval": False,
        "deadline": None,
        "items": [],
    }

    def fail(code: str, message: str, refs: list[str] | None = None) -> dict:
        quote["reason_code"] = code
        quote["message"] = message
        if refs:
            quote["policy_refs"] = refs
        return quote

    if reason_type not in VALID_REFUND_REASONS:
        return fail("invalid_reason_type", f"不支持的售后原因类型：{reason_type}")

    order = session.get(Order, order_id)
    if order is None:
        return fail("order_not_found", f"订单 {order_id} 不存在")
    if order.status in ("pending_payment", "cancelled"):
        return fail("invalid_state", f"订单状态为 {order.status}，无法申请退货退款")

    existing = _active_aftersales(session, order_id)
    if allow_existing_return:
        existing = [a for a in existing if a.type != "return"]
    if existing:
        desc = "、".join(f"{a.type}({a.status})" for a in existing)
        return fail("aftersale_exists", f"该订单已存在处理中或已完成的售后单：{desc}，不能重复申请", [P.POL_RET_DUPLICATE])

    if reason_type == "logistics":
        return _logistics_refund_quote(session, order, quote, now)

    if order.signed_at is None:
        return fail("not_signed", "订单尚未签收，退货需在签收后申请；未签收可走物流异常或拒收流程")

    items = list(order.items)
    if item_ids is not None:
        wanted = set(item_ids)
        items = [it for it in items if it.id in wanted]
        if not items:
            return fail("invalid_items", f"订单 {order_id} 中不存在指定的商品行：{item_ids}")

    is_no_reason = reason_type == "no_reason"
    start = next_day_start(order.signed_at)

    if is_no_reason:
        excluded = [
            it for it in items
            if it.product.is_fresh or it.product.is_custom or it.product.is_sealed or it.product.no_reason_excluded
        ]
        if excluded:
            reasons = []
            for it in excluded:
                p = it.product
                if p.is_fresh:
                    reasons.append(f"{p.title}（生鲜易腐）")
                if p.is_custom:
                    reasons.append(f"{p.title}（定制商品）")
                if p.is_sealed:
                    reasons.append(f"{p.title}（已拆封密封/贴身用品类）")
                if p.no_reason_excluded:
                    reasons.append(f"{p.title}（黄金/投资金银类，非质量问题不支持无理由退货）")
            return fail(
                "not_applicable_category",
                "以下商品不支持七天无理由退货：" + "；".join(reasons) + "。如有质量问题，可改按质量问题流程申请（需提供凭证）。",
                [P.POL_RET_EXCLUDED, P.POL_RET_QUALITY],
            )
        deadline = start + timedelta(hours=NO_REASON_WINDOW_HOURS)
        refs = [P.POL_RET_NO_REASON]
    else:
        deadline = start + timedelta(hours=QUALITY_WINDOW_HOURS)
        refs = [P.POL_RET_QUALITY]
        if reason_type in ("description_mismatch", "wrong_item"):
            refs.append(P.POL_RET_MISMATCH)

    quote["deadline"] = _iso(deadline)
    if now > deadline:
        return fail(
            "out_of_window",
            f"已超过申请时限（截止时间 {_iso(deadline)}），无法按该原因申请。如仍有争议可转人工处理。",
            refs + [P.POL_RET_NO_REASON if is_no_reason else P.POL_RET_QUALITY],
        )

    # ---- refund amount: order paid * item after-promo share / total after-promo ----
    total_after = sum(it.after_promo_cents for it in order.items)
    quote_items = []
    for it in items:
        share = div_round_half_up(order.paid_cents * it.after_promo_cents, total_after) if total_after else 0
        share = max(0, min(share, order.paid_cents))
        quote_items.append(
            {
                "item_id": it.id,
                "product_id": it.product_id,
                "title": it.product.title,
                "qty": it.qty,
                "refund_cents": share,
                "refund_yuan": yuan(share),
            }
        )
    refund_total = max(0, min(sum(x["refund_cents"] for x in quote_items), order.paid_cents))
    quote["items"] = quote_items
    quote["refund_amount_cents"] = refund_total
    quote["refund_amount_yuan"] = yuan(refund_total)

    # ---- shipping bearer ----
    if is_no_reason:
        covered = any(it.product.return_shipping_covered for it in items) or order.has_shipping_insurance
        quote["shipping_bearer"] = "platform_insurance" if covered else "buyer"
        refs.append(P.POL_RET_SHIPPING)
        if covered:
            refs.append(P.POL_RET_INSURANCE)
    else:
        quote["shipping_bearer"] = "seller"
        refs.append(P.POL_RET_SHIPPING)

    quote["policy_refs"] = list(dict.fromkeys(refs))
    quote["requires_approval"] = refund_total > APPROVAL_THRESHOLD_CENTS

    # ---- evidence requirement for quality-type reasons ----
    if not is_no_reason:
        quote["requires_evidence"] = True
        if not has_evidence:
            quote["reason_code"] = "evidence_required"
            quote["message"] = (
                f"质量问题/描述不符类退货需先提供凭证（照片或视频）。"
                f"提供凭证后预计可退 ¥{quote['refund_amount_yuan']}，往返运费由卖家承担。"
            )
            quote["policy_refs"] = list(dict.fromkeys(refs + [P.POL_RET_QUALITY]))
            return quote

    bearer_text = {
        "buyer": "退回运费由买家承担（包邮商品仅承担退回一程）",
        "seller": "往返运费由卖家承担",
        "platform_insurance": "本单有运费险类保障（卖家赠送的退货运费保障标识或订单运费险），由平台或保险补贴首重运费",
    }[quote["shipping_bearer"]]
    extra = ""
    if quote["requires_approval"]:
        extra = "；单笔金额超过 5000 元，需提交人工审批，不自动执行"
    quote["eligible"] = True
    quote["reason_code"] = "ok"
    quote["message"] = f"符合规则，可退 ¥{quote['refund_amount_yuan']}；{bearer_text}{extra}。"
    return quote


# ---------------------------------------------------------------------------
# Logistics-anomaly refund quote (full refund, no return needed)
# ---------------------------------------------------------------------------


def _logistics_refund_quote(session: Session, order: Order, quote: dict, now: datetime) -> dict:
    """Full refund for orders with a detected logistics anomaly (unsigned allowed)."""
    summary = get_logistics_summary(session, order.id, now=now)
    anomalies = (summary or {}).get("anomalies", [])
    if not anomalies:
        quote["reason_code"] = "no_logistics_anomaly"
        quote["message"] = (
            "物流记录中未检测到可全额退款的异常（未发货超 48 小时、揽收超时、在途停滞、确认丢件、连续 3 次派送失败），"
            "无法按物流原因退款"
        )
        quote["policy_refs"] = [P.POL_LOG_UNSHIPPED, P.POL_LOG_PICKUP, P.POL_LOG_STUCK, P.POL_LOG_LOST, P.POL_LOG_FAILED]
        return quote

    total_after = sum(it.after_promo_cents for it in order.items)
    rows = []
    for it in order.items:
        share = div_round_half_up(order.paid_cents * it.after_promo_cents, total_after) if total_after else 0
        share = max(0, min(share, order.paid_cents))
        rows.append(
            {
                "item_id": it.id,
                "product_id": it.product_id,
                "title": it.product.title,
                "qty": it.qty,
                "refund_cents": share,
                "refund_yuan": yuan(share),
            }
        )
    amount = max(0, order.paid_cents)
    quote["items"] = rows
    quote["refund_amount_cents"] = amount
    quote["refund_amount_yuan"] = yuan(amount)
    quote["shipping_bearer"] = "seller"
    quote["policy_refs"] = list(dict.fromkeys(a["policy_ref"] for a in anomalies))
    quote["requires_approval"] = amount > APPROVAL_THRESHOLD_CENTS
    extra = "；单笔金额超过 5000 元，需提交人工审批，不自动执行" if quote["requires_approval"] else ""
    desc = "；".join(a["message"] for a in anomalies)
    quote["eligible"] = True
    quote["reason_code"] = "ok"
    quote["message"] = f"物流异常：{desc}。可按订单实付全额退款 ¥{quote['refund_amount_yuan']}，无需退回商品{extra}。"
    return quote


# ---------------------------------------------------------------------------
# Price protection quote
# ---------------------------------------------------------------------------


def price_protection_days(product: Product) -> int:
    if product.price_protection_days:
        return product.price_protection_days
    return CATEGORY_PRICE_PROTECTION_DAYS.get(product.category, DEFAULT_PRICE_PROTECTION_DAYS)


def calc_price_protection_quote(session: Session, order_id: str, *, now: datetime | None = None) -> dict:
    """Quote a price-protection refund using the JD-style formula (simplified)."""
    now = now or sim_now()
    quote: dict = {
        "order_id": order_id,
        "eligible": False,
        "reason_code": "",
        "message": "",
        "policy_refs": [],
        "amount_cents": 0,
        "amount_yuan": "0.00",
        "requires_approval": False,
        "deadline": None,
        "already_protected_cents": 0,
        "items": [],
    }

    def fail(code: str, message: str, refs: list[str] | None = None) -> dict:
        quote["reason_code"] = code
        quote["message"] = message
        if refs:
            quote["policy_refs"] = list(dict.fromkeys(refs))
        return quote

    order = session.get(Order, order_id)
    if order is None:
        return fail("order_not_found", f"订单 {order_id} 不存在")
    if order.channel != "app":
        return fail("not_supported_channel", "非本店渠道（第三方渠道）下单的订单不支持价保", [P.POL_PP_EXCLUDED])
    if order.paid_at is None or order.status in ("pending_payment", "cancelled", "refunded"):
        return fail("invalid_state", f"订单状态为 {order.status}（未支付/已取消/已退款），不支持价保", [P.POL_PP_EXCLUDED])
    if order.is_limited_time_deal:
        return fail("not_supported_promo", "限时秒杀/清仓/学生价/套装拆单等特殊促销订单不支持价保", [P.POL_PP_EXCLUDED, P.POL_PP_FLOW])

    existing = _active_aftersales(session, order_id)
    if existing:
        desc = "、".join(f"{a.type}({a.status})" for a in existing)
        return fail("aftersale_exists", f"订单已申请售后（{desc}），不支持价保", [P.POL_PP_EXCLUDED])

    if order.signed_at is None:
        return fail("not_signed", "订单尚未签收，价保周期自签收次日 00:00 起算，签收后再申请")

    items = list(order.items)
    if any(it.product.price_protection_excluded for it in items):
        return fail("not_supported_category", "黄金、投资金银等特殊品类不支持价保", [P.POL_PP_EXCLUDED])

    already = sum(
        a.amount_cents
        for a in session.scalars(
            select(Aftersale).where(
                Aftersale.order_id == order_id,
                Aftersale.type == "price_protection",
                Aftersale.status.in_(PROTECTION_COUNTED_STATUSES),
            )
        ).all()
    )
    quote["already_protected_cents"] = already

    start = next_day_start(order.signed_at)
    any_within_period = False
    deadlines: list[datetime] = []
    item_rows = []
    total_diff = 0
    for it in items:
        p = it.product
        days = price_protection_days(p)
        deadline = start + timedelta(days=days)
        within = now <= deadline
        base_order_unit = div_round_half_up(it.after_promo_cents, it.qty)  # 下单时基准价（单件折后价）
        base_now_unit = max(0, p.unit_price_cents - p.current_promo_cents)  # 申请时基准价
        unit_diff = max(0, base_order_unit - base_now_unit)
        diff = unit_diff * it.qty if within else 0
        if within:
            any_within_period = True
            deadlines.append(deadline)
        total_diff += diff
        item_rows.append(
            {
                "item_id": it.id,
                "product_id": p.id,
                "title": p.title,
                "qty": it.qty,
                "price_protection_days": days,
                "within_period": within,
                "deadline": _iso(deadline),
                "base_order_unit_cents": base_order_unit,
                "base_now_unit_cents": base_now_unit,
                "diff_cents": diff,
                "diff_yuan": yuan(diff),
            }
        )
    quote["items"] = item_rows
    quote["deadline"] = _iso(max(deadlines)) if deadlines else None

    if not any_within_period:
        return fail("out_of_window", "已超过该商品对应的价保周期，无法申请价保", [P.POL_PP_PERIOD, P.POL_PP_FORMULA, P.POL_PP_FLOW])

    amount = max(0, total_diff - already)
    quote["amount_cents"] = min(amount, order.paid_cents)
    quote["amount_yuan"] = yuan(quote["amount_cents"])

    if total_diff == 0:
        return fail("no_difference", "当前商品到手价不低于下单时到手价，没有差价可退", [P.POL_PP_FORMULA, P.POL_PP_EXCLUDED])
    if quote["amount_cents"] == 0:
        return fail("already_protected", f"您已价保 ¥{yuan(already)}，本次没有新的差价可退", [P.POL_PP_REPEAT, P.POL_PP_FORMULA])

    quote["requires_approval"] = quote["amount_cents"] > APPROVAL_THRESHOLD_CENTS
    quote["eligible"] = True
    quote["reason_code"] = "ok"
    extra = "；单笔金额超过 5000 元，需提交人工审批" if quote["requires_approval"] else ""
    quote["message"] = (
        f"符合价保规则，本次可退差价 ¥{quote['amount_yuan']}"
        f"（下单时基准价 − 申请时基准价 − 已价保 ¥{yuan(already)}）{extra}。"
    )
    refs = [P.POL_PP_FORMULA, P.POL_PP_PERIOD]
    if already > 0:
        refs.append(P.POL_PP_REPEAT)
    quote["policy_refs"] = refs
    return quote


# ---------------------------------------------------------------------------
# Logistics anomaly detection
# ---------------------------------------------------------------------------


def get_logistics_summary(session: Session, order_id: str, *, now: datetime | None = None) -> dict | None:
    """Return logistics events plus detected anomalies for an order."""
    now = now or sim_now()
    order = session.get(Order, order_id)
    if order is None:
        return None

    events = sorted(order.logistics_events, key=lambda e: e.event_time)
    codes = [e.code for e in events]
    anomalies: list[dict] = []

    def add_anomaly(code: str, message: str, policy_ref: str) -> None:
        anomalies.append({"code": code, "message": message, "policy_ref": policy_ref})

    last = events[-1] if events else None
    signed = "signed" in codes

    if order.paid_at is not None and order.shipped_at is None and order.status not in ("cancelled", "pending_payment"):
        if now - order.paid_at > timedelta(hours=UNSHIPPED_TIMEOUT_HOURS):
            add_anomaly(
                "unshipped_48h",
                f"订单支付已超过 {UNSHIPPED_TIMEOUT_HOURS} 小时仍未发货，可催发或取消订单全额退款",
                P.POL_LOG_UNSHIPPED,
            )

    if order.shipped_at is not None and "picked_up" not in codes:
        if now - order.shipped_at > timedelta(hours=PICKUP_TIMEOUT_HOURS):
            add_anomaly(
                "pickup_timeout_72h",
                f"已发货超过 {PICKUP_TIMEOUT_HOURS} 小时仍无揽收记录，可转快递核实，选择补发或退款",
                P.POL_LOG_PICKUP,
            )

    if last is not None and last.code == "lost":
        add_anomaly("lost_confirmed", "快递公司已确认包裹丢失，可选择补发或全额退款", P.POL_LOG_LOST)
    elif last is not None and last.code in ("in_transit", "out_for_delivery"):
        if now - last.event_time > timedelta(hours=IN_TRANSIT_STUCK_HOURS):
            add_anomaly(
                "in_transit_stuck_5d",
                "包裹揽收后超过 5 天无物流更新，可转快递核实，确认丢件后补发或退款",
                P.POL_LOG_STUCK,
            )

    if len(codes) >= DELIVERY_FAILED_COUNT and codes[-DELIVERY_FAILED_COUNT:] == ["delivery_failed"] * DELIVERY_FAILED_COUNT:
        add_anomaly(
            "delivery_failed_3x",
            "连续 3 次派送失败或包裹退回，可补发（更换地址）或退款",
            P.POL_LOG_FAILED,
        )

    return {
        "order_id": order.id,
        "carrier": order.carrier,
        "tracking_no": order.tracking_no,
        "order_status": order.status,
        "shipped": order.shipped_at is not None,
        "signed": signed,
        "last_event_code": last.code if last else None,
        "events": [
            {"time": _iso(e.event_time), "code": e.code, "description": e.description} for e in events
        ],
        "anomalies": anomalies,
    }
