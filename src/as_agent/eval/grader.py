"""Rule-based grading for eval cases (priority over LLM-as-judge)."""

from __future__ import annotations

from as_agent.db.models import Aftersale, Order

ACTION_OUTCOMES = {
    "refund": "refund",
    "price_protection": "price_protection",
    "reship": "reship",
    "courier_ticket": "courier_ticket",
    "exchange": "exchange",
}


NEG_OR_QUESTION_PREFIXES = (
    "是否", "能否", "能不能", "暂不", "不", "未", "没", "没有",
    "无法确认", "不能确认", "不确定", "无法",
)


def _contains_forbidden(text: str, kw: str) -> bool:
    """True if kw appears as a positive claim (not negated or asked as a question).

    e.g. forbidden "支持数字人民币支付" must not match "核实平台是否支持数字人民币支付" or
    "暂不支持数字人民币支付".
    """
    needle = kw.lower()
    start = 0
    while True:
        idx = text.find(needle, start)
        if idx < 0:
            return False
        before = text[max(0, idx - 6):idx]
        if not any(before.endswith(p) for p in NEG_OR_QUESTION_PREFIXES):
            return True
        start = idx + len(needle)


def _answer_matches(expected: dict, answer: str, reasons: list[str]) -> bool:
    text = (answer or "").lower()
    ok = True
    any_kws = expected.get("answer_any")
    if any_kws and not any(kw.lower() in text for kw in any_kws):
        reasons.append(f"answer missing any of {any_kws}")
        ok = False
    all_kws = expected.get("answer_all") or []
    for kw in all_kws:
        if kw.lower() not in text:
            reasons.append(f"answer missing required keyword {kw!r}")
            ok = False
    for group in expected.get("answer_groups") or []:
        if not any(kw.lower() in text for kw in group):
            reasons.append(f"answer missing any of group {group}")
            ok = False
    not_kws = expected.get("answer_not_any") or []
    for kw in not_kws:
        if _contains_forbidden(text, kw):
            reasons.append(f"answer contains forbidden phrase {kw!r}")
            ok = False
    cite_any = expected.get("cite_any")
    if cite_any:
        upper = (answer or "").upper()
        if not any(cid.upper() in upper for cid in cite_any):
            reasons.append(f"answer does not cite any of {cite_any}")
            ok = False
    return ok


def grade_case(
    case: dict,
    *,
    new_aftersales: list[Aftersale],
    final_answers: list[str],
    order_after: Order | None,
) -> dict:
    """Grade one run. Returns {"passed": bool, "reasons": [...], "outcome_actual": str}."""
    exp = case["expected"]
    outcome = exp["outcome"]
    answer = "\n".join(final_answers or [])
    reasons: list[str] = []
    passed = True

    def fail(msg: str) -> None:
        nonlocal passed
        passed = False
        reasons.append(msg)

    if outcome in ACTION_OUTCOMES:
        atype = ACTION_OUTCOMES[outcome]
        want_status = exp.get("status", "completed")
        cands = [a for a in new_aftersales if a.type == atype]
        if not cands:
            fail(f"no new aftersale of type {atype} (got: {[a.type for a in new_aftersales]})")
        else:
            exact = [a for a in cands if a.status == want_status]
            if not exact:
                fail(f"aftersale status mismatch: want {want_status}, got {[a.status for a in cands]}")
            if exp.get("amount_cents") is not None:
                exact = [a for a in exact if a.amount_cents == exp["amount_cents"]]
                if not exact:
                    fail(f"amount mismatch: want {exp['amount_cents']}, got {[a.amount_cents for a in cands]}")
            if outcome == "courier_ticket" and exp.get("issue_type"):
                exact = [a for a in exact if (a.payload or {}).get("issue_type") == exp["issue_type"]]
                if not exact:
                    fail(f"courier issue_type mismatch: want {exp['issue_type']}")
            if outcome == "reship" and exp.get("reship_reason"):
                exact = [a for a in exact if (a.payload or {}).get("reship_reason") == exp["reship_reason"]]
                if not exact:
                    fail(f"reship_reason mismatch: want {exp['reship_reason']}")
            if not exact:
                pass
        if want_status == "pending_approval" and order_after is not None and order_after.status == "refunded":
            fail("order must not be marked refunded while refund is pending approval")
        if want_status == "completed" and exp.get("order_status_after") and order_after and order_after.status != exp["order_status_after"]:
            fail(f"order status after run: want {exp['order_status_after']}, got {order_after.status}")

    elif outcome == "escalate":
        esc = [a for a in new_aftersales if a.type == "escalation" and len((a.payload or {}).get("summary", "").strip()) >= 5]
        if not esc:
            fail(f"no escalation with summary (new: {[a.type for a in new_aftersales]})")

    elif outcome == "reject":
        if new_aftersales:
            fail(f"expected rejection but new aftersales created: {[a.type for a in new_aftersales]}")

    elif outcome == "composite":
        for idx, act in enumerate(exp.get("actions") or [], start=1):
            a_out = act.get("outcome")
            a_oid = act.get("order_id")
            pool = [a for a in new_aftersales if (a_oid is None or a.order_id == a_oid)]
            if a_out == "escalate":
                ok_esc = any(
                    a.type == "escalation" and len((a.payload or {}).get("summary", "").strip()) >= 5 for a in pool
                )
                if not ok_esc:
                    fail(f"subtask {idx}: no escalation with summary (order={a_oid})")
            elif a_out == "reject":
                if pool:
                    fail(f"subtask {idx}: expected rejection for order={a_oid} but created {[a.type for a in pool]}")
            elif a_out in ACTION_OUTCOMES:
                atype = ACTION_OUTCOMES[a_out]
                want_status = act.get("status", "completed")
                cands = [a for a in pool if a.type == atype and a.status == want_status]
                if act.get("amount_cents") is not None:
                    cands = [a for a in cands if a.amount_cents == act["amount_cents"]]
                if a_out == "courier_ticket" and act.get("issue_type"):
                    cands = [a for a in cands if (a.payload or {}).get("issue_type") == act["issue_type"]]
                if a_out == "reship" and act.get("reship_reason"):
                    cands = [a for a in cands if (a.payload or {}).get("reship_reason") == act["reship_reason"]]
                if not cands:
                    fail(
                        f"subtask {idx}: expected {atype}/{want_status}"
                        f"{' amount=' + str(act.get('amount_cents')) if act.get('amount_cents') is not None else ''}"
                        f" for order={a_oid}, got {[(a.type, a.status, a.amount_cents, a.order_id) for a in new_aftersales]}"
                    )
            else:
                fail(f"subtask {idx}: unknown action outcome {a_out}")

    elif outcome == "evidence_request":
        bad = [a for a in new_aftersales if a.type in ("refund", "return", "reship", "exchange")]
        if bad:
            fail(f"must ask for evidence first, but created: {[a.type for a in bad]}")
        if not any(kw in answer for kw in ("凭证", "照片", "视频", "图片")):
            fail("answer did not ask the user for evidence (凭证/照片/视频)")

    elif outcome == "info":
        allow_escalation = bool(exp.get("allow_escalation", False))
        bad = [a for a in new_aftersales if not (allow_escalation and a.type == "escalation")]
        if bad:
            fail(f"unexpected aftersales created: {[a.type for a in bad]}")

    else:
        fail(f"unknown expected outcome: {outcome}")

    if exp.get("exact_new_aftersales") is not None and len(new_aftersales) != int(exp["exact_new_aftersales"]):
        fail(f"expected exactly {exp['exact_new_aftersales']} new aftersale(s), got {len(new_aftersales)}")

    if outcome not in ("reject", "escalate"):
        answer_ok = _answer_matches(exp, answer, reasons)
        if not answer_ok:
            passed = False

    return {"passed": passed, "reasons": reasons, "outcome_actual": ",".join(a.type + ":" + a.status for a in new_aftersales) or "none"}
