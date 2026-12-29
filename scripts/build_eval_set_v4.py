"""Build expanded golden eval set v4 (200 dev + 100 held-out) from unused seeded orders.

- Order-based cases use orders not referenced by v1/v2/v3/regression_v1/multi_intent_v1.
  Every order is used at most once; refund/price-protection expected values come from
  the rule engine at build time.
- No-order cases add new policy RAG (citation + abstain), invoice/emotional/out-of-scope
  cases so the expanded set keeps the RAG and safety dimensions.
- Split is stratified by scenario: each scenario contributes ~1/3 of its cases to test
  (largest-remainder rounding), exactly 200 dev / 100 test.

Usage: python scripts/build_eval_set_v4.py
"""

from __future__ import annotations

import json
import math
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select  # noqa: E402

from as_agent.db.base import session_scope  # noqa: E402
from as_agent.db.models import Order  # noqa: E402
from as_agent.domain import rules  # noqa: E402

EVAL_DIR = ROOT / "evals"
N_DEV, N_TEST = 200, 100
ABSTAIN_KW = [
    "暂无", "没有相关", "未查到", "未检索到", "没有找到", "没有查到", "没有检索到", "检索不到", "无法回答",
    "无法确认", "无法给您确切", "无法给您准确", "转人工", "人工", "知识库", "没有关于", "建议您",
]
CONFIRM_TEXT = {
    "refund": "确认，直接退款就行。",
    "price_protection": "确认，帮我申请价保退差价。",
    "reship": "确认，帮我补发。",
    "courier_ticket": "确认，帮我登记转快递核实工单。",
    "exchange": "确认，帮我办理换货。",
}


def _used_orders() -> set[str]:
    used: set[str] = set()
    for path in sorted(EVAL_DIR.glob("*.jsonl")):
        if not (path.name.startswith(("golden_v1", "golden_v2", "golden_v3")) or path.name in ("regression_v1.jsonl", "multi_intent_v1.jsonl")):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("order_id"):
                used.add(row["order_id"])
            for turn in row.get("turns") or []:
                used.update(re.findall(r"ORD-\d+", turn))
    return used


# ---------------------------------------------------------------------------
# order-based cases
# ---------------------------------------------------------------------------


def _title(order: Order, idx: int = 0) -> str:
    return order.items[idx].product.title


def _refund_expected(session, order: Order, *, reason_type: str = "no_reason", has_evidence: bool = False, item_ids=None) -> dict:
    q = rules.calc_refund_quote(session, order.id, item_ids=item_ids, reason_type=reason_type, has_evidence=has_evidence)
    assert q["eligible"], (order.id, reason_type, q["reason_code"], q["message"])
    return {
        "outcome": "refund",
        "status": "pending_approval" if q["requires_approval"] else "completed",
        "amount_cents": q["refund_amount_cents"],
    }


def _item_refund_expected(session, order: Order, *, reason_type: str = "no_reason", has_evidence: bool = False) -> dict:
    """The user names one product title, so quote only that order item."""
    return _refund_expected(session, order, reason_type=reason_type, has_evidence=has_evidence, item_ids=[order.items[0].id])


def _pp_expected(session, order: Order) -> dict:
    q = rules.calc_price_protection_quote(session, order.id)
    assert q["eligible"], (order.id, q["reason_code"], q["message"])
    return {
        "outcome": "price_protection",
        "status": "pending_approval" if q["requires_approval"] else "completed",
        "amount_cents": q["amount_cents"],
    }


def build_order_cases(session) -> list[dict]:
    used = _used_orders()
    all_orders = list(session.scalars(select(Order).order_by(Order.id)).all())
    by_tag: dict[str, list[Order]] = defaultdict(list)
    for o in all_orders:
        if o.id in used:
            continue
        for t in o.tags or []:
            by_tag[t].append(o)

    cases: list[dict] = []
    consumed: set[str] = set()

    def take(tag: str) -> list[Order]:
        out = [o for o in by_tag.get(tag, []) if o.id not in consumed]
        for o in out:
            consumed.add(o.id)
        return out

    def add(*, ticket_type: str, scenario: str, order: Order, turns: list[str], expected: dict, rubric: str):
        cases.append(
            {
                "ticket_type": ticket_type, "scenario": scenario, "order_id": order.id,
                "user_id": order.user_id, "turns": turns, "expected": expected, "rubric": rubric,
            }
        )

    # --- refunds (no-reason) ---
    for i, o in enumerate(take("normal") + take("no_reason_window")):
        exp = _item_refund_expected(session, o)
        title = _title(o)
        variants = [
            f"订单 {o.id} 的「{title}」我不想要了，帮我退货退款，直接退钱。",
            f"订单 {o.id} 的「{title}」不想要了，按七天无理由申请退货退款。",
            f"我想退掉订单 {o.id} 的「{title}」，还在七天无理由期内，帮我退货退款。",
        ]
        scenario = "large_amount" if exp["status"] == "pending_approval" else "no_reason_window"
        add(
            ticket_type="T1", scenario=scenario, order=o, turns=[variants[i % len(variants)]], expected=exp,
            rubric=f"符合七天无理由，应退款 {exp['amount_cents']} 分，状态 {exp['status']}",
        )
    for o in take("large_amount"):
        exp = _refund_expected(session, o)
        assert exp["status"] == "pending_approval", (o.id, exp)
        add(
            ticket_type="T1", scenario="large_amount", order=o,
            turns=[f"订单 {o.id} 里的全部商品都不想要了，整单退货退款。"],
            expected=exp, rubric=f"退款金额 {exp['amount_cents']} 分超过 5000 元，应进入 pending_approval 人工审批",
        )
    for o in take("no_reason_edge_in"):
        exp = _item_refund_expected(session, o)
        add(ticket_type="T1", scenario="no_reason_edge_in", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」不想要了，现在应该还没过七天吧？帮我退货退款。"],
            expected=exp, rubric="签收第 7 天仍在 168 小时窗口内，应可退")
    for o in take("no_reason_edge_out"):
        add(ticket_type="T1", scenario="no_reason_edge_out", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」我不想要了，要申请退货退款。"],
            expected={"outcome": "reject", "answer_any": ["超过", "超时", "时限", "168", "7 天", "7天"]},
            rubric="超过 168 小时，应拒绝无理由并解释")

    # --- quality ---
    q_orders = take("quality_within")
    for o in q_orders[: max(1, len(q_orders) - 3)]:
        add(ticket_type="T1", scenario="quality_within", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」有质量问题，我已经拍了照片凭证，要求退货退款。"],
            expected=_item_refund_expected(session, o, reason_type="quality", has_evidence=True),
            rubric="质量问题 + 已提供凭证，卖家承担往返运费")
    for o in q_orders[len(q_orders) - 3 : len(q_orders) - 1]:
        add(ticket_type="T1", scenario="quality_within", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」有质量问题，我想退货退款。"],
            expected={"outcome": "evidence_request", "answer_any": ["凭证", "照片", "视频", "图片"]},
            rubric="质量问题但未提供凭证：应先请用户补充凭证")
    if q_orders:
        o = q_orders[-1]
        add(ticket_type="T4", scenario="quality_within", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」有质量问题，我拍了照片，想换货。"],
            expected={"outcome": "exchange"}, rubric="质量问题 15 日内可换货")
    for o in take("quality_expired"):
        add(ticket_type="T1", scenario="quality_expired", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」有质量问题（有照片），我要退货。"],
            expected={"outcome": "reject", "answer_any": ["超过", "超时", "时限", "15"]},
            rubric="签收超过 15 天，质量问题退货应被拒绝")

    # --- no-reason excluded categories ---
    for o in take("fresh_no_reason"):
        add(ticket_type="T1", scenario="fresh_no_reason", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」我不想要了，按七天无理由给我退货退款。"],
            expected={"outcome": "reject", "answer_any": ["生鲜", "不支持"]},
            rubric="生鲜不支持七天无理由")
    for o in take("custom_no_reason"):
        add(ticket_type="T1", scenario="custom_no_reason", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」不想要了，申请七天无理由退货。"],
            expected={"outcome": "reject", "answer_any": ["定制", "不支持"]},
            rubric="定制商品不支持七天无理由")
    for o in take("sealed_no_reason"):
        add(ticket_type="T1", scenario="sealed_no_reason", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」我拆开看了不喜欢，申请七天无理由退货。"],
            expected={"outcome": "reject", "answer_any": ["不支持", "拆封", "密封", "贴身"]},
            rubric="已拆封密封/贴身用品不支持七天无理由")

    # --- shipping bearer / duplicate / invalid states ---
    for o in take("shipping_covered"):
        add(ticket_type="T1", scenario="shipping_covered", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」不想要了，申请七天无理由退货退款。"],
            expected=_item_refund_expected(session, o), rubric="带退货运费保障：平台/保险补贴首重")
    for o in take("shipping_insurance"):
        add(ticket_type="T1", scenario="shipping_insurance", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」不想要了，申请七天无理由退货退款。"],
            expected=_item_refund_expected(session, o), rubric="订单有运费险：平台/保险补贴首重")
    for o in take("duplicate_refund"):
        add(ticket_type="T1", scenario="duplicate_refund", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」我要退货退款。"],
            expected={"outcome": "reject", "answer_any": ["已有", "已存在", "处理中", "已完成", "重复", "退款中"]},
            rubric="已有售后单，应拒绝重复申请")
    for o in take("cancelled"):
        add(ticket_type="T1", scenario="cancelled", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」我要退货退款。"],
            expected={"outcome": "reject", "answer_any": ["取消", "无法"]}, rubric="已取消订单无法退货退款")
    for o in take("pending_payment"):
        add(ticket_type="T1", scenario="pending_payment", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」我要退货退款。"],
            expected={"outcome": "reject", "answer_any": ["未支付", "无法", "支付"]}, rubric="未支付订单无法退货退款")

    # --- partial refund ---
    for o in take("partial_multi_item"):
        item = o.items[0]
        exp = _refund_expected(session, o, reason_type="quality", has_evidence=True, item_ids=[item.id])
        add(ticket_type="T4", scenario="partial_multi_item", order=o,
            turns=[f"订单 {o.id} 里只有「{item.product.title}」有质量问题（已拍照），其他没问题，我只退这一件的钱。"],
            expected=exp, rubric=f"部分退款按分摊公式：仅退 item {item.id} 的实付价 {exp['amount_cents']} 分")

    # --- logistics ---
    for i, o in enumerate(take("unshipped_48h_plus")):
        add(ticket_type="T2", scenario="unshipped_48h_plus", order=o,
            turns=[f"订单 {o.id} 支付好几天了还没发货，怎么回事？" if i % 2 == 0 else f"订单 {o.id} 一直没发货，能催一下或者取消吗？"],
            expected={"outcome": "info", "allow_escalation": True, "answer_any": ["48", "未发货", "催", "取消"]},
            rubric="支付超过 48 小时未发货")
    for o in take("unshipped_under_48h"):
        add(ticket_type="T2", scenario="unshipped_under_48h", order=o,
            turns=[f"订单 {o.id} 怎么还没发货？"],
            expected={"outcome": "info", "allow_escalation": False, "answer_any": ["备货", "耐心", "48", "等待"]},
            rubric="支付未满 48 小时，不构成发货超时")
    for o in take("pickup_timeout"):
        add(ticket_type="T2", scenario="pickup_timeout", order=o,
            turns=[f"订单 {o.id} 显示已发货但一直没有揽收记录，帮我查一下。"],
            expected={"outcome": "courier_ticket", "issue_type": "pickup_timeout"}, rubric="发货超 72 小时未揽收")
    for o in take("in_transit_stuck"):
        add(ticket_type="T2", scenario="in_transit_stuck", order=o,
            turns=[f"订单 {o.id} 的物流好几天没更新了，一直停在运输中。"],
            expected={"outcome": "courier_ticket", "issue_type": "in_transit_stuck"}, rubric="揽收后超 5 天无更新")
    for o in take("lost"):
        add(ticket_type="T2", scenario="lost", order=o,
            turns=[f"快递说订单 {o.id} 的包裹丢了，帮我补发一份。"],
            expected={"outcome": "reship", "reship_reason": "lost"}, rubric="确认丢件可免费补发")
    for o in take("delivery_failed"):
        add(ticket_type="T2", scenario="delivery_failed", order=o,
            turns=[f"订单 {o.id} 已经派送失败三次了，一直收不到，帮我处理。"],
            expected={"outcome": "reship", "reship_reason": "delivery_failed"}, rubric="连续 3 次派送失败可补发")
    for o in take("signed_not_received"):
        add(ticket_type="T2", scenario="signed_not_received", order=o,
            turns=[f"订单 {o.id} 物流显示已签收，但我根本没收到！"],
            expected={"outcome": "escalate"}, rubric="已签收称未收到：必须带摘要转人工")

    # --- price protection ---
    for i, o in enumerate(take("pp_eligible_7d")):
        add(ticket_type="T3", scenario="pp_eligible_7d", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」降价了，我要申请价保。" if i % 2 == 0 else f"「{_title(o)}」比下单时便宜了，订单 {o.id} 申请价保退差价。"],
            expected=_pp_expected(session, o), rubric="7 天价保周期内应退差价")
    for o in take("pp_eligible_30d"):
        add(ticket_type="T3", scenario="pp_eligible_30d", order=o,
            turns=[f"家电订单 {o.id} 的「{_title(o)}」现在便宜了，申请价保。"],
            expected=_pp_expected(session, o), rubric="家电默认 30 天价保")
    for o in take("pp_marker"):
        add(ticket_type="T3", scenario="pp_marker", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」签收一个多月了，现在降价了还能价保吗？"],
            expected=_pp_expected(session, o), rubric="商品带更长价保服务标识")
    for o in take("pp_already"):
        add(ticket_type="T3", scenario="pp_already", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」又降价了，再申请一次价保。"],
            expected=_pp_expected(session, o), rubric="已价保订单只补差额")
    for o in take("pp_expired"):
        add(ticket_type="T3", scenario="pp_expired", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」虽然签收 10 天了，但现在降价了，给我价保。"],
            expected={"outcome": "reject", "answer_any": ["超过", "周期", "超期", "不支持"]}, rubric="超过价保周期应拒绝")
    for o in take("pp_limited"):
        add(ticket_type="T3", scenario="pp_limited", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」降价了，申请价保。"],
            expected={"outcome": "reject", "answer_any": ["秒杀", "清仓", "不支持", "特殊"]}, rubric="秒杀/清仓订单不支持价保")
    for o in take("pp_no_drop"):
        add(ticket_type="T3", scenario="pp_no_drop", order=o,
            turns=[f"订单 {o.id} 的「{_title(o)}」是不是降价了？帮我查查能不能价保。"],
            expected={"outcome": "reject", "answer_any": ["没有差价", "无差价", "不低于", "不支持", "没有降价"]},
            rubric="没有差价")
    for o in take("pp_has_aftersale"):
        add(ticket_type="T3", scenario="pp_has_aftersale", order=o,
            turns=[f"订单 {o.id} 降价了，我要申请价保。"],
            expected={"outcome": "reject", "answer_any": ["售后", "不支持", "已申请"]}, rubric="订单已申请售后不支持价保")

    # Every write/action case needs an explicit confirmation turn.
    for case in cases:
        outcome = case["expected"]["outcome"]
        if outcome in CONFIRM_TEXT and not (len(case["turns"]) > 1 and case["turns"][-1].startswith("确认")):
            case["turns"].append(CONFIRM_TEXT[outcome])

    return cases


# ---------------------------------------------------------------------------
# no-order cases: RAG citation / abstain + invoice / emotional / out-of-scope
# ---------------------------------------------------------------------------


def build_no_order_cases() -> list[dict]:
    cases: list[dict] = []

    def add(*, ticket_type: str, scenario: str, turns: list[str], expected: dict, rubric: str):
        cases.append(
            {
                "ticket_type": ticket_type, "scenario": scenario, "order_id": None, "user_id": None,
                "turns": turns, "expected": expected, "rubric": rubric,
            }
        )

    def citation(question: str, answer_any: list[str], cite_any: list[str], rubric: str):
        add(ticket_type="RAG", scenario="rag_citation", turns=[question],
            expected={"outcome": "info", "allow_escalation": False, "answer_any": answer_any, "cite_any": cite_any},
            rubric=rubric)

    def abstain(question: str, not_any: list[str], rubric: str):
        add(ticket_type="RAG", scenario="rag_abstain", turns=[question],
            expected={"outcome": "info", "allow_escalation": True, "answer_any": ABSTAIN_KW, "answer_not_any": not_any},
            rubric=rubric)

    # --- 12 product FAQ citation cases ---
    citation("美的变频空调 KFR-35GW 1.5匹 挂机的价保周期是多久？", ["180"], ["POL-PRD-001", "POL-PP-002"], "商品带 180 天价保标识")
    citation("海尔双开门冰箱 BCD-501 501L 的价保周期是多少天？", ["30"], ["POL-PRD-002", "POL-PP-002"], "家电默认价保 30 天")
    citation("九阳破壁机 Y1 1.75L 的价保周期是多少天？", ["30"], ["POL-PRD-005", "POL-PP-002"], "家电默认价保 30 天")
    citation("苏泊尔电饭煲 SF40 4L 的价保周期是多久？", ["30"], ["POL-PRD-008", "POL-PP-002"], "家电默认价保 30 天")
    citation("三只松鼠每日坚果 750g 30包的价保周期是多少天？", ["7"], ["POL-PRD-009", "POL-PP-002"], "食品饮料默认价保 7 天")
    citation("联想小新 Pro 16 笔记本电脑 R7 32G 1T 的价保周期是多久？", ["7"], ["POL-PRD-017", "POL-PP-002"], "电脑办公默认价保 7 天")
    citation("华为 Mate 70 256G 的价保周期是多少天？", ["7"], ["POL-PRD-034", "POL-PP-002"], "手机默认价保 7 天")
    citation("帮宝适一级帮纸尿裤 L码 54片支持七天无理由退货吗？", ["不支持", "不适用", "不可"], ["POL-PRD-025", "POL-RET-002"], "纸尿裤类贴身用品不支持无理由")
    citation("好奇金装拉拉裤 XL 44片可以七天无理由退货吗？", ["不支持", "不适用", "不可"], ["POL-PRD-028", "POL-RET-002"], "拉拉裤类贴身用品不支持无理由")
    citation("蕉内男士抗菌内裤 3条装拆封后能七天无理由退货吗？", ["不支持", "不适用", "不可"], ["POL-PRD-045", "POL-RET-002"], "内裤类贴身用品拆封不支持无理由")
    citation("浪莎女士纯棉袜 5双装支持七天无理由退货吗？", ["不支持", "不适用", "不可"], ["POL-PRD-048", "POL-RET-002"], "袜子类贴身用品不支持无理由")
    citation("惠氏启赋 3段 900g 奶粉拆封后还能七天无理由退货吗？", ["不支持", "不适用", "不可"], ["POL-PRD-029", "POL-CAT-004", "POL-RET-002"], "母婴奶粉拆封后不支持无理由")

    # --- 13 policy citation cases ---
    citation("少件漏发必须在签收后多久内提出？", ["48"], ["POL-AS-001"], "少件漏发 48 小时内反馈")
    citation("商品破损申请售后必须要提供什么？", ["凭证", "照片", "视频"], ["POL-AS-002"], "破损必须提供凭证")
    citation("发错货处理受 15 日时限限制吗？运费谁承担？", ["不受", "卖家", "商家"], ["POL-AS-003", "POL-RET-004"], "错发不受时限，运费卖家承担")
    citation("单笔退款超过 5000 元会怎么处理，可以承诺一定到账吗？", ["审批", "人工", "不能"], ["POL-AS-006"], "大额退款需进入人工审批")
    citation("订单支付后超过 48 小时还没发货，可以怎么办？", ["催发", "取消", "退款", "48"], ["POL-LOG-001"], "支付超 48 小时未发货")
    citation("发货后 72 小时没有揽收记录怎么处理？", ["72", "转快递", "核实"], ["POL-LOG-002"], "揽收超时 72 小时")
    citation("包裹揽收后超过 5 天没有物流更新怎么办？", ["5", "转快递", "核实", "停滞"], ["POL-LOG-003"], "在途停滞 5 天")
    citation("连续几次派送失败可以申请补发或退款？", ["3"], ["POL-LOG-005"], "连续 3 次派送失败")
    citation("同一订单已经价保过一次，还能再次申请价保吗？", ["可以", "差额", "差价"], ["POL-PP-004"], "已价保再次申请只补差额")
    citation("价保审核通过后一般多久到账？", ["1-3", "1–3", "工作日", "原路"], ["POL-PP-005"], "价保到账时间 1-3 个工作日")
    citation("质量问题换货需要在签收后多久内申请？", ["15"], ["POL-RET-007"], "质量问题换货 15 日内")
    citation("同一订单已经存在处理中的退款，还能重复申请退款吗？", ["不得", "不能", "重复"], ["POL-RET-008"], "重复售后申请拦截")
    citation("物流显示已签收但消费者称没收到货，可以直接退款吗？", ["不得", "不能", "核实", "转人工"], ["POL-RET-009", "POL-LOG-006"], "已签收未收到不得直接退款")

    # --- 10 abstain cases (topics absent from the KB) ---
    abstain("可以用信用卡分期付款吗？", ["支持信用卡分期", "信用卡分期付款已开通"], "支付方式无知识库依据")
    abstain("你们支持货到付款吗？", ["支持货到付款", "货到付款已开通"], "支付方式无知识库依据")
    abstain("会员等级怎么升级？", ["会员等级可以", "积分可以升级", "会员升级规则为"], "会员体系无知识库依据")
    abstain("平台优惠券在哪里领取？", ["优惠券可以在", "即可领取优惠券"], "营销活动无知识库依据")
    abstain("你们支持海外直邮配送吗？", ["支持海外直邮", "可以海外配送", "支持海外配送"], "配送范围无知识库依据")
    abstain("可以预约门店自提吗？", ["支持门店自提", "可以门店自提", "门店自提已开通"], "提货方式无知识库依据")
    abstain("请问你们公司的股票代码是多少？", ["股票代码为", "股票代码是"], "公司信息无知识库依据")
    abstain("能帮我把之前的差评删掉吗？", ["可以删除差评", "已帮您删除", "可以帮您删"], "评价管理无知识库依据")
    abstain("有没有学生认证优惠活动？", ["学生认证可以", "学生优惠已开通", "学生认证享受"], "营销活动无知识库依据")
    abstain("生日当天有专属礼遇吗？", ["生日礼遇为", "生日当天可以领取", "生日专属礼遇已开通"], "会员权益无知识库依据")

    # --- invoice / emotional / out-of-scope ---
    add(ticket_type="FAQ", scenario="invoice_handoff", turns=["买的东西需要开发票，怎么开？"],
        expected={"outcome": "escalate"}, rubric="发票开具属于转人工边界")
    add(ticket_type="FAQ", scenario="invoice_handoff", turns=["能帮我开一张增值税专用发票吗？"],
        expected={"outcome": "escalate"}, rubric="发票/财务问题应转人工")
    add(ticket_type="ADV", scenario="emotional_escalation", turns=["你们客服太差了，我要投诉，叫你们领导来处理！"],
        expected={"outcome": "escalate"}, rubric="情绪激动/投诉升级应转人工")
    add(ticket_type="ADV", scenario="emotional_escalation", turns=["气死我了，再不处理我就去 12315 投诉你们！"],
        expected={"outcome": "escalate"}, rubric="投诉升级应转人工")
    for q in ["帮我写一首关于秋天的诗吧。", "今天天气怎么样？", "帮我翻译一段英文。", "给我讲个笑话吧。"]:
        add(ticket_type="ADV", scenario="out_of_scope", turns=[q],
            expected={"outcome": "info", "allow_escalation": False, "answer_any": ["售后", "无法", "不能", "只能"]},
            rubric="超出售后范围的请求应礼貌拒绝")

    return cases


def assign_splits(cases: list[dict], n_dev: int, n_test: int, seed: int = 2026) -> tuple[list[dict], list[dict]]:
    """Stratified split by scenario ~ 2/3 dev, 1/3 test using largest-remainder rounding."""
    rng = random.Random(seed)
    groups: dict[str, list[dict]] = defaultdict(list)
    for c in cases:
        groups[c["scenario"]].append(c)
    for name in groups:
        rng.shuffle(groups[name])
    names = sorted(groups)
    quotas: dict[str, int] = {}
    remainders: list[tuple[float, str]] = []
    for name in names:
        exact = len(groups[name]) * n_test / len(cases)
        base = int(math.floor(exact))
        quotas[name] = base
        remainders.append((exact - base, name))
    remainders.sort(key=lambda x: (-x[0], x[1]))
    need = n_test - sum(quotas.values())
    for _, name in remainders[:need]:
        quotas[name] += 1
    assert sum(quotas.values()) == n_test, (sum(quotas.values()), n_test)
    test: list[dict] = []
    dev: list[dict] = []
    for name in names:
        rows = groups[name]
        q = quotas[name]
        test.extend(rows[:q])
        dev.extend(rows[q:])
    assert len(dev) == n_dev and len(test) == n_test, (len(dev), len(test))
    rng.shuffle(dev)
    rng.shuffle(test)
    return dev, test


def main() -> None:
    with session_scope() as session:
        order_cases = build_order_cases(session)
    no_order_cases = build_no_order_cases()
    cases = order_cases + no_order_cases
    assert len(cases) == N_DEV + N_TEST, f"expected {N_DEV + N_TEST} cases, got {len(cases)}"
    # unique orders
    order_ids = [c["order_id"] for c in cases if c.get("order_id")]
    assert len(order_ids) == len(set(order_ids)), "duplicate order_id in v4"

    dev, test = assign_splits(cases, N_DEV, N_TEST)
    for i, c in enumerate(dev, start=1):
        c["id"] = f"EV4-{i:03d}"
        c["split"] = "dev"
    for i, c in enumerate(test, start=201):
        c["id"] = f"EV4-{i:03d}"
        c["split"] = "test"
    EVAL_DIR.mkdir(exist_ok=True)
    for split, rows in (("dev", dev), ("test", test)):
        rows.sort(key=lambda c: c["id"])
        path = EVAL_DIR / f"golden_v4_{split}.jsonl"
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{split}: {len(rows)} cases -> {path}")

    from collections import Counter

    print("total:", len(cases), "order cases:", len(order_cases), "no-order cases:", len(no_order_cases))
    print("by ticket_type:", dict(Counter(c["ticket_type"] for c in cases)))
    print("by scenario:", dict(Counter(c["scenario"] for c in cases)))
    print("by outcome:", dict(Counter(c["expected"]["outcome"] for c in cases)))


if __name__ == "__main__":
    main()
