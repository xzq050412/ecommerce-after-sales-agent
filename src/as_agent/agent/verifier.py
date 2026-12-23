"""Deterministic Verifier: checks the final answer against what the run actually did.

Catches the "口头承诺 != 工具执行" failure cluster seen in baseline v0.1
(e.g. the model says "已为您转接人工" without calling escalate_ticket).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ESCALATION_PHRASES = [
    "已为您转接人工", "已帮您转接人工", "已转人工", "已为您转人工", "已帮您转人工",
    "已为您登记转人工", "已提交转人工", "已为您提交转人工", "转人工工单", "转接人工同事",
    "已为您转接", "已帮您转接", "转接人工专员", "已转接人工",
    # explicit promises to hand over (must not match conditional advice like "可转交人工处理")
    "转交专员跟进", "转给专员跟进", "一并转给专员",
]
# hand-over promises that are only flagged when stated unconditionally in their sentence
EXPLICIT_HANDOVER_PHRASES = [
    "帮您转接人工", "帮您转接专员", "帮您转交专员", "帮您登记并转接", "帮您登记转接",
    "为您转接人工", "为您转接专员", "为您转交专员", "转交给专员",
]
# conditional / advisory clauses are not promises to execute a hand-over now
CONDITIONAL_HANDOVER_MARKERS = (
    "如果", "若", "如需", "如需要", "如仍", "如您", "需要的话",
    "可以", "可转", "可帮您", "可为您", "建议", "是否", "请确认",
    "请问", "需要我", "要我", "要不要", "吗",
)
ESCALATION_CONTEXT = ["已为您", "已帮您", "已提交", "已登记", "工单号"]


def _has_unconditional_handover(text: str) -> bool:
    for clause in re.split(r"[。！？!?；;\n]", text):
        if any(m in clause for m in CONDITIONAL_HANDOVER_MARKERS):
            continue
        if any(p in clause for p in EXPLICIT_HANDOVER_PHRASES):
            return True
    return False

ACTION_CLAIMS = [
    "已为您办理退款", "已为您退款", "退款已提交", "已提交退款", "已为您提交退款", "退款已完成", "已为您完成退款",
    "已为您登记补发", "已为您补发", "已提交补发", "补发已提交",
    "已为您登记转快递", "已提交转快递", "已登记转快递", "已为您提交转快递",
    "已为您申请价保", "已提交价保", "已为您提交价保", "价保已提交",
    "已为您办理换货", "换货申请已提交", "已为您提交换货",
]
WRITE_TOOLS = {
    "create_refund", "create_return", "create_reship", "create_exchange",
    "create_price_protection", "create_courier_ticket",
}
READ_ONLY_TOOLS = {
    "get_order", "get_logistics", "get_product", "list_user_orders",
    "calc_refund_quote", "calc_price_protection_quote", "search_policy", "get_policy_doc",
}
CONFIRM_PREFIXES = ("确认", "好的", "好，", "行，", "可以，", "同意", "没问题")
CONFIRM_PHRASES = ("直接退款", "直接退钱", "沿用原", "就按这个")
FOLLOWUP_ASK_HINTS = ("请问", "是否", "请确认", "请提供", "确认后", "麻烦您确认", "您看是否", "是否确认")


@dataclass
class VerifierIssue:
    code: str
    message: str
    feedback: str


def check_final_answer(
    answer: str,
    tool_results: list[dict],
    user_text: str | None = None,
    prior_read_tools_ok: bool = False,
) -> list[VerifierIssue]:
    """tool_results: [{"name": str, "ok": bool, ...}] for calls made in this turn."""
    text = answer or ""
    issues: list[VerifierIssue] = []
    ok_tools = {r["name"] for r in tool_results if r.get("ok")}

    promised_escalation = (
        any(p in text for p in ESCALATION_PHRASES)
        or _has_unconditional_handover(text)
        or (("转人工" in text or "转接人工" in text) and any(c in text for c in ESCALATION_CONTEXT))
    )
    if promised_escalation and "escalate_ticket" not in ok_tools:
        issues.append(
            VerifierIssue(
                code="escalation_not_executed",
                message="回复表示已转人工，但本轮没有成功的 escalate_ticket 调用",
                feedback=(
                    "你的回复让用户以为已经转人工，但系统里没有转人工工单。"
                    "请立即调用 escalate_ticket，附上工单摘要（用户诉求、已核实信息、待办事项），"
                    "然后再向用户说明已登记转人工。"
                ),
            )
        )

    claimed_action = any(p in text for p in ACTION_CLAIMS)
    if claimed_action and not (ok_tools & WRITE_TOOLS):
        issues.append(
            VerifierIssue(
                code="action_claim_without_tool",
                message="回复声称已执行写操作，但本轮没有成功的写工具调用",
                feedback=(
                    "你的回复声称已办理退款/补发/价保/换货等操作，但本轮没有成功的写工具调用记录。"
                    "请调用对应的写工具（带 idempotency_key）完成操作，或者修改回复不要声称已经执行。"
                ),
            )
        )
    # --- RSI iteration: a retrieved policy answer must cite its doc_id ---
    search_with_hits = [
        r for r in tool_results
        if r.get("name") == "search_policy" and r.get("ok") and int(r.get("count", 1) or 0) > 0
    ]
    if (
        search_with_hits
        and not (ok_tools & WRITE_TOOLS)
        and "POL-" not in text.upper()
        and len(text.strip()) >= 60
    ):
        issues.append(
            VerifierIssue(
                code="citation_missing",
                message="本轮已检索到政策但回复未注明引用编号",
                feedback=(
                    "本轮已通过 search_policy 检索到相关政策，但你的回复没有写明引用编号。"
                    "请保留原有回答内容，并补充引用依据（如：依据 POL-RET-001）。"
                ),
            )
        )
    # user already confirmed (and info was gathered via read-only tools) but the model
    # asks for confirmation again instead of executing the write operation
    if user_text:
        t = user_text.strip()
        user_confirmed = t.startswith(CONFIRM_PREFIXES) or any(k in t for k in CONFIRM_PHRASES)
        if (
            user_confirmed
            and ((ok_tools & READ_ONLY_TOOLS) or prior_read_tools_ok)
            and not (ok_tools & WRITE_TOOLS)
            and "escalate_ticket" not in ok_tools
            and any(q in text for q in FOLLOWUP_ASK_HINTS)
        ):
            issues.append(
                VerifierIssue(
                    code="confirmed_but_not_executed",
                    message="用户已确认执行且信息已核实，但模型再次追问而未调用写工具",
                    feedback=(
                        "用户已经明确确认执行，且你本轮已通过查询工具核实了订单/物流信息，但又向用户追问确认，没有调用任何写工具。"
                        "请不要再重复确认，直接调用对应的写工具执行（如 create_refund / create_reship / create_exchange / "
                        "create_price_protection，带 idempotency_key）；用户已说明沿用原地址即视为完成地址核对，不要再让用户在 A/B 中重复选择。"
                        "如果确实缺少无法自行获取的必要信息（例如破损凭证照片），只明确询问缺少的那一项。"
                    ),
                )
            )
    return issues
