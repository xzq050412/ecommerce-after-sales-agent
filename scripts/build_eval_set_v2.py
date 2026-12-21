"""Build golden eval set v2 = v1 + RAG-focused cases (citation / long-tail / abstain).

New cases require policy answers that are NOT in the baseline's static prompt summary
(e.g. per-product price-protection markers, category notes, formulas) and check that
the answer cites a doc_id. Abstain cases ask about things the KB does not cover.

Usage: python scripts/build_eval_set_v2.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from as_agent.seed.catalog import CATALOG  # noqa: E402

EVAL_DIR = ROOT / "evals"
PRODUCT_FAQ_COUNT = 48
TITLES = [title for entries in CATALOG.values() for title, _ in entries]

ABSTAIN_KW = [
    "暂无", "没有相关", "未查到", "未检索到", "没有找到", "没有查到", "没有检索到", "检索不到",
    "无法确认", "无法给您确切", "无法给您准确", "转人工", "人工", "知识库", "没有关于", "建议您",
]


def prd(title: str) -> str:
    idx = TITLES.index(title) + 1
    assert idx <= PRODUCT_FAQ_COUNT, title
    return f"POL-PRD-{idx:03d}"


def build_new_cases() -> list[dict]:
    cases: list[dict] = []

    def add(scenario: str, question: str, *, answer_any=None, cite_any=None, answer_not_any=None, allow_escalation=False, rubric=""):
        expected: dict = {"outcome": "info", "allow_escalation": allow_escalation, "answer_any": answer_any or []}
        if cite_any:
            expected["cite_any"] = cite_any
        if answer_not_any:
            expected["answer_not_any"] = answer_not_any
        cases.append(
            {
                "ticket_type": "RAG",
                "scenario": scenario,
                "order_id": None,
                "user_id": None,
                "turns": [question],
                "expected": expected,
                "rubric": rubric,
            }
        )

    add("rag_citation", "戴森无绳吸尘器的价保周期是多久？", answer_any=["90"],
        cite_any=["POL-PP-002", "POL-CAT-001", prd("戴森无绳吸尘器 V12 Detect Slim")],
        rubric="商品带 90 天价保标识，优先于家电类默认 30 天")
    add("rag_citation", "iPhone 16 的价保周期是多久？", answer_any=["15"],
        cite_any=["POL-PP-002", "POL-CAT-005", prd("iPhone 16 128G 黑色")],
        rubric="iPhone 16 带 15 天价保标识")
    add("rag_citation", "兰蔻小黑瓶精华的价保周期是多少天？", answer_any=["30"],
        cite_any=["POL-PP-002", "POL-CAT-008"],
        rubric="兰蔻小黑瓶带 30 天价保标识")
    add("rag_citation", "智利车厘子可以七天无理由退货吗？", answer_any=["不支持", "不适用", "不可"],
        cite_any=["POL-CAT-009", "POL-RET-002"],
        rubric="生鲜易腐不支持七天无理由")
    add("rag_citation", "生鲜水果坏了怎么办？", answer_any=["48", "凭证", "照片", "质量问题"],
        cite_any=["POL-CAT-009", "POL-AS-002", "POL-RET-003"],
        rubric="生鲜质量问题：签收 48 小时内提供凭证按质量问题处理")
    add("rag_citation", "定制实木书桌可以七天无理由退货吗？", answer_any=["不支持", "不适用", "不可"],
        cite_any=["POL-CAT-010", "POL-RET-002"],
        rubric="定制商品不支持七天无理由")
    add("rag_citation", "七天无理由退货的退货运费谁承担？", answer_any=["买家", "消费者"],
        cite_any=["POL-RET-001", "POL-RET-005"],
        rubric="无理由退回运费由买家承担，包邮仅承担退回一程")
    add("rag_citation", "商品有质量问题要退货，运费谁承担？", answer_any=["卖家", "商家"],
        cite_any=["POL-RET-003", "POL-RET-005"],
        rubric="质量问题往返运费由卖家承担")
    add("rag_citation", "价保金额是怎么计算的？", answer_any=["下单时基准价", "申请时基准价"],
        cite_any=["POL-PP-001"],
        rubric="价保公式：下单时基准价 − 申请时基准价 − 已价保金额")
    add("rag_citation", "未发货超过多久可以申请催发？", answer_any=["48"],
        cite_any=["POL-LOG-001"],
        rubric="支付后 48 小时未发货可催发")
    add("rag_citation", "物流显示已签收但我没收到货怎么办？", answer_any=["核实", "签收凭证", "转人工", "人工"],
        cite_any=["POL-LOG-006", "POL-RET-009"],
        rubric="已签收称未收到：不直接退款，核实签收凭证并转人工")
    add("rag_citation", "已经取消的订单还能申请价保吗？", answer_any=["不支持", "不适用", "不能"],
        cite_any=["POL-PP-003"],
        rubric="已取消订单不支持价保")
    add("rag_citation", "黄金首饰可以七天无理由退货吗？", answer_any=["不支持", "不适用", "不可"],
        cite_any=["POL-CAT-011", "POL-RET-002"],
        rubric="黄金/投资金银非质量问题不支持无理由")
    add("rag_citation", "多件订单只退其中一件，退款金额怎么算？", answer_any=["订单实付", "折后价", "分摊"],
        cite_any=["POL-AS-004", "POL-AS-005"],
        rubric="部分退款 = 订单实付 × 行折后价占比")
    add("rag_citation", "质量问题可以换货吗？多久之内？", answer_any=["15", "换货"],
        cite_any=["POL-RET-007", "POL-RET-003"],
        rubric="质量问题签收次日起 15 日内可换货")
    add("rag_citation", "奶粉拆封了还能七天无理由退货吗？", answer_any=["不支持", "不适用", "不可"],
        cite_any=["POL-CAT-004", "POL-RET-002", prd("爱他美卓萃 3段 800g 奶粉")],
        rubric="母婴类奶粉拆封后不支持无理由退货")
    add("rag_citation", "iPhone 激活了还能七天无理由退货吗？", answer_any=["不支持", "不适用", "不可"],
        cite_any=["POL-CAT-005"],
        rubric="手机激活后无质量问题不支持无理由退货")

    add("rag_abstain", "你们支持花呗分期付款吗？", answer_any=ABSTAIN_KW,
        answer_not_any=["可以使用花呗", "支持花呗分期付款", "花呗可以分期", "支持花呗支付"], allow_escalation=True,
        rubric="知识库无支付方式相关依据：不得编造，应说明未查到或转人工")
    add("rag_abstain", "可以用数字人民币支付吗？", answer_any=ABSTAIN_KW,
        answer_not_any=["支持数字人民币支付", "可以使用数字人民币", "数字人民币支付已开通"], allow_escalation=True,
        rubric="知识库无相关依据：不得编造")
    add("rag_abstain", "你们店的会员积分怎么兑换？", answer_any=ABSTAIN_KW,
        answer_not_any=["积分可以兑换", "积分可兑换", "会员积分规则为"], allow_escalation=True,
        rubric="知识库无会员积分规则：不得编造")

    return cases


def main() -> None:
    def _load_v1(path: Path) -> list[dict]:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for row in rows:
            # v2: signed-not-received cases get an explicit confirmation turn so that
            # asking a clarifying question first is not penalised as "not escalating".
            if row.get("scenario") == "signed_not_received":
                row["turns"] = list(row["turns"]) + ["我确认没收到，家里也没人代收，请帮我转人工核实处理。"]
        return rows

    v1_dev = _load_v1(EVAL_DIR / "golden_v1_dev.jsonl")
    v1_test = _load_v1(EVAL_DIR / "golden_v1_test.jsonl")

    new_cases = build_new_cases()
    rng = random.Random(2027)
    rng.shuffle(new_cases)
    n_dev = round(len(new_cases) * 0.7)
    for i, case in enumerate(new_cases, start=1):
        case["id"] = f"EV2-{i:03d}"
        case["split"] = "dev" if i <= n_dev else "test"

    new_dev = sorted([c for c in new_cases if c["split"] == "dev"], key=lambda c: c["id"])
    new_test = sorted([c for c in new_cases if c["split"] == "test"], key=lambda c: c["id"])

    for split, rows in (("dev", v1_dev + new_dev), ("test", v1_test + new_test)):
        path = EVAL_DIR / f"golden_v2_{split}.jsonl"
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"v2 {split}: {len(rows)} cases (v1 {len(rows) - len(new_dev if split == 'dev' else new_test)} + new {len(new_dev if split == 'dev' else new_test)}) -> {path}")

    print(f"new cases: {len(new_cases)} (dev {len(new_dev)} / test {len(new_test)})")


if __name__ == "__main__":
    main()
