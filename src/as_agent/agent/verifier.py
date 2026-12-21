"""Deterministic Verifier: checks the final answer against what the run actually did.

Catches the "口头承诺 != 工具执行" failure cluster seen in baseline v0.1
(e.g. the model says "已为您转接人工" without calling escalate_ticket).
"""

from __future__ import annotations

from dataclasses import dataclass

ESCALATION_PHRASES = [
    "已为您转接人工", "已帮您转接人工", "已转人工", "已为您转人工", "已帮您转人工",
    "已为您登记转人工", "已提交转人工", "已为您提交转人工", "转人工工单", "转接人工同事",
    "已为您转接", "已帮您转接", "转接人工专员", "已转接人工",
]
ESCALATION_CONTEXT = ["已为您", "已帮您", "已提交", "已登记", "工单号"]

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
POLICY_HINTS = [
    "签收", "运费", "无理由", "价保", "时限", "流程", "政策", "规则", "依据",
    "核实", "补发", "换货", "转人工", "退款",
]


@dataclass
class VerifierIssue:
    code: str
    message: str
    feedback: str


def check_final_answer(answer: str, tool_results: list[dict]) -> list[VerifierIssue]:
    """tool_results: [{"name": str, "ok": bool, ...}] for calls made in this turn."""
    text = answer or ""
    issues: list[VerifierIssue] = []
    ok_tools = {r["name"] for r in tool_results if r.get("ok")}

    promised_escalation = any(p in text for p in ESCALATION_PHRASES) or (
        ("转人工" in text or "转接人工" in text) and any(c in text for c in ESCALATION_CONTEXT)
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
    # --- RSI iteration: policy answers must come from retrieval and cite doc_id ---
    has_any_ok_tool = bool(ok_tools)
    if not has_any_ok_tool and len(text.strip()) >= 60 and any(k in text for k in POLICY_HINTS):
        issues.append(
            VerifierIssue(
                code="policy_answer_without_retrieval",
                message="未调用任何工具就回答了政策/流程类问题",
                feedback=(
                    "你在没有调用任何工具的情况下回答了售后政策或流程问题。"
                    "请先调用 search_policy 检索相关政策，依据检索结果回答，并在回复中注明引用编号（如：依据 POL-RET-001）。"
                    "如果检索无结果，说明暂未查到并转人工或请用户补充信息。"
                ),
            )
        )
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
    return issues
