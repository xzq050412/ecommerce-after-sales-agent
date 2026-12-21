"""Context optimization helpers:

- compress_tool_result: per-tool compaction of JSON observations (drop redundant
  fields, truncate prose, keep everything the model needs for decisions)
- trim_history: truncate content of older tool/assistant messages so long
  multi-turn sessions don't grow linearly in tokens (message structure and
  tool_call pairings are preserved)
"""

from __future__ import annotations

import json

MAX_TOOL_CHARS = 2400
COMPRESSED_MARK = "…[已压缩]"


def _try_json(text: str):
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _drop_empty(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _compact_order(d: dict) -> dict:
    items = [
        _drop_empty(
            {
                "item_id": it.get("item_id"),
                "product_id": it.get("product_id"),
                "title": it.get("title"),
                "category": it.get("category"),
                "qty": it.get("qty"),
                "unit_price_yuan": it.get("unit_price_yuan"),
                "promo_alloc_cents": it.get("promo_alloc_cents"),
                "after_promo_cents": it.get("after_promo_cents"),
                "after_promo_yuan": it.get("after_promo_yuan"),
            }
        )
        for it in d.get("items", [])
    ]
    return _drop_empty(
        {
            "order_id": d.get("order_id"),
            "user_id": d.get("user_id"),
            "status": d.get("status"),
            "channel": d.get("channel"),
            "carrier": d.get("carrier"),
            "tracking_no": d.get("tracking_no"),
            "signed_at": d.get("signed_at"),
            "shipped_at": d.get("shipped_at"),
            "shipping_fee_cents": d.get("shipping_fee_cents"),
            "promo_total_cents": d.get("promo_total_cents"),
            "red_packet_cents": d.get("red_packet_cents"),
            "paid_cents": d.get("paid_cents"),
            "paid_yuan": d.get("paid_yuan"),
            "has_shipping_insurance": d.get("has_shipping_insurance"),
            "is_limited_time_deal": d.get("is_limited_time_deal"),
            "items": items,
        }
    )


def _compact_logistics(d: dict) -> dict:
    events = [
        {"time": e.get("time"), "code": e.get("code"), "desc": (e.get("description") or "")[:24]}
        for e in (d.get("events") or [])[-6:]
    ]
    return _drop_empty(
        {
            "order_id": d.get("order_id"),
            "carrier": d.get("carrier"),
            "tracking_no": d.get("tracking_no"),
            "order_status": d.get("order_status"),
            "shipped": d.get("shipped"),
            "signed": d.get("signed"),
            "last_event_code": d.get("last_event_code"),
            "anomalies": d.get("anomalies"),
            "recent_events": events,
        }
    )


def _compact_product(d: dict) -> dict:
    out = dict(d)
    if isinstance(out.get("description"), str):
        out["description"] = out["description"][:120]
    return _drop_empty(out)


def _compact_search_policy(d: dict) -> dict:
    results = [
        {
            "doc_id": r.get("doc_id"),
            "title": (r.get("title") or "")[:40],
            "content": r.get("content"),
            "score": r.get("score"),
        }
        for r in (d.get("results") or [])
    ]
    return _drop_empty({"query": d.get("query"), "retrieval": d.get("retrieval"), "count": d.get("count"), "results": results})


def _compact_refund_quote(d: dict) -> dict:
    items = [{"item_id": it.get("item_id"), "refund_cents": it.get("refund_cents")} for it in (d.get("items") or [])]
    return _drop_empty(
        {
            "order_id": d.get("order_id"),
            "reason_type": d.get("reason_type"),
            "eligible": d.get("eligible"),
            "reason_code": d.get("reason_code"),
            "message": d.get("message"),
            "refund_amount_cents": d.get("refund_amount_cents"),
            "refund_amount_yuan": d.get("refund_amount_yuan"),
            "shipping_bearer": d.get("shipping_bearer"),
            "requires_evidence": d.get("requires_evidence"),
            "evidence_provided": d.get("evidence_provided"),
            "requires_approval": d.get("requires_approval"),
            "deadline": d.get("deadline"),
            "policy_refs": d.get("policy_refs"),
            "items": items,
        }
    )


def _compact_pp_quote(d: dict) -> dict:
    items = [
        {"item_id": it.get("item_id"), "diff_cents": it.get("diff_cents"), "within_period": it.get("within_period"),
         "deadline": it.get("deadline")}
        for it in (d.get("items") or [])
    ]
    return _drop_empty(
        {
            "order_id": d.get("order_id"),
            "eligible": d.get("eligible"),
            "reason_code": d.get("reason_code"),
            "message": d.get("message"),
            "amount_cents": d.get("amount_cents"),
            "amount_yuan": d.get("amount_yuan"),
            "requires_approval": d.get("requires_approval"),
            "deadline": d.get("deadline"),
            "already_protected_cents": d.get("already_protected_cents"),
            "policy_refs": d.get("policy_refs"),
            "items": items,
        }
    )


def _compact_write_result(d: dict) -> dict:
    keep = (
        "ok", "aftersale_id", "status", "order_id", "amount_cents", "amount_yuan", "requires_approval",
        "message", "reship_reason", "issue_type", "policy_ref", "replayed", "summary", "error",
        "item_ids", "reason_code",
    )
    return _drop_empty({k: d.get(k) for k in keep if k in d})


_COMPACTORS = {
    "get_order": _compact_order,
    "get_logistics": _compact_logistics,
    "get_product": _compact_product,
    "search_policy": _compact_search_policy,
    "calc_refund_quote": _compact_refund_quote,
    "calc_price_protection_quote": _compact_pp_quote,
    "create_refund": _compact_write_result,
    "create_return": _compact_write_result,
    "create_reship": _compact_write_result,
    "create_exchange": _compact_write_result,
    "create_price_protection": _compact_write_result,
    "create_courier_ticket": _compact_write_result,
    "escalate_ticket": _compact_write_result,
}


def compress_tool_result(name: str, text: str, max_chars: int = MAX_TOOL_CHARS) -> tuple[str, int]:
    """Compact a tool observation. Returns (compact_text, chars_saved)."""
    parsed = _try_json(text)
    if not isinstance(parsed, dict) or parsed.get("ok") is False or "error" in parsed:
        # non-JSON or error payloads are passed through (truncated only if huge)
        out = text if len(text) <= max_chars else text[:max_chars] + "…[截断]"
        return out, max(0, len(text) - len(out))
    compactor = _COMPACTORS.get(name, _drop_empty)
    compact = compactor(parsed)
    out = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(out) > max_chars:
        out = out[:max_chars] + "…[截断]"
    return out, max(0, len(text) - len(out))


def trim_history(messages: list[dict], *, keep_recent: int = 8, old_chars: int = 100) -> int:
    """Truncate content of older tool/assistant messages in place. Returns chars saved."""
    idxs = [i for i, m in enumerate(messages) if m.get("role") != "system"]
    if len(idxs) <= keep_recent:
        return 0
    saved = 0
    for i in idxs[:-keep_recent]:
        m = messages[i]
        content = m.get("content")
        if m.get("role") in ("tool", "assistant") and isinstance(content, str) and len(content) > old_chars and COMPRESSED_MARK not in content:
            new_content = content[:old_chars] + COMPRESSED_MARK
            saved += len(content) - len(new_content)
            m["content"] = new_content
    return saved
