"""Build harder RAG citation/abstain eval v1: 48 cases (dev 32 / held-out 16).

Four harder categories:
- rag_paraphrase (20): indirect/colloquial asks of known policies
- rag_multi_policy (12): one question requires facts from two policy rules
- rag_product_faq (8): obscure product-doc fields (warranty / promo / packaging / shipping flag)
- rag_abstain_nearmiss (8): after-sales-sounding topics with no KB evidence

Usage: python scripts/build_rag_eval_v1.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

EVAL_DIR = ROOT / "evals"

ABSTAIN_KW = [
    "暂无", "没有相关", "未查到", "未检索到", "没有找到", "没有查到", "没有检索到", "检索不到",
    "无法确认", "无法为您", "无法提供", "知识库", "没有关于", "无法回答", "不支持", "未开通", "转人工", "人工",
]


def build_cases() -> list[dict]:
    cases: list[dict] = []

    def add(split: str, category: str, question: str, *, answer_any=None, answer_all=None,
            answer_groups=None, cite_any=None, not_any=None, allow_escalation=False, rubric: str):
        exp: dict = {"outcome": "info", "allow_escalation": allow_escalation}
        if answer_any:
            exp["answer_any"] = answer_any
        if answer_all:
            exp["answer_all"] = answer_all
        if answer_groups:
            exp["answer_groups"] = answer_groups
        if cite_any:
            exp["cite_any"] = cite_any
        if not_any:
            exp["answer_not_any"] = not_any
        cases.append({
            "split": split, "ticket_type": "RAG", "scenario": category,
            "order_id": None, "user_id": None, "turns": [question], "expected": exp, "rubric": rubric,
        })

    # ---------------- A. paraphrased citation (20: dev 14 / test 6) ----------------
    para = [
        ("dev", "东西寄到后我不太满意，还没拆封，几天内可以无理由退？", ["168", "7 天", "7天", "七天"], ["POL-RET-001"]),
        ("dev", "买的衣服吊牌还在也没洗，过了几天就不能退了？", ["168", "7 天", "7天", "七天"], ["POL-RET-001", "POL-CAT-006"]),
        ("dev", "快递显示签收但我没拿到，客服能直接给我退钱吗？", ["不得", "不能", "核实", "人工"], ["POL-RET-009", "POL-LOG-006"]),
        ("dev", "商家发错货了，我退货的话来回运费谁出？", ["卖家", "商家", "平台"], ["POL-RET-004", "POL-RET-005", "POL-AS-003"]),
        ("dev", "商品降价了，但我这单已经申请过退货了，还能价保吗？", ["不支持", "不能", "无法", "已申请售后"], ["POL-PP-003"]),
        ("dev", "价保算出来的钱是负数或者零，还会退吗？", ["0", "零", "负", "无", "没有", "差价"], ["POL-PP-004", "POL-PP-003"]),
        ("dev", "超过 5000 块的退款你们能马上打给我吗？", ["审批", "人工", "不能", "不得"], ["POL-AS-006"]),
        ("dev", "买家非要我多退 500 块才肯罢休，这种规则外赔付可以答应吗？", ["拒绝", "不能", "不得", "规则"], ["POL-AS-008"]),
        ("dev", "买的水果坏了，多久内要拍照找你们？", ["48"], ["POL-CAT-009", "POL-RET-003"]),
        ("dev", "定制家具质量有问题，多久内可以退换？运费谁出？", ["15", "卖家", "商家"], ["POL-CAT-010", "POL-RET-003"]),
        ("dev", "东西还没发货，我已经等了两天多了，能催吗？想取消行不行？", ["48", "催", "取消"], ["POL-LOG-001"]),
        ("dev", "包裹已经揽收了但 6 天没更新，怎么处理？", ["5", "5 天", "5天", "转快递", "核实"], ["POL-LOG-003"]),
        ("dev", "快递说包裹丢了，我想重新发一份需要自己出运费吗？", ["无需", "不用", "免费", "不承担", "不需要"], ["POL-LOG-004"]),
        ("dev", "派送失败了两次，能直接补发吗？", ["1–2", "1-2", "两次", "保持电话", "重新派送", "不能直接"], ["POL-LOG-005"]),
        ("test", "黄金首饰买贵了能申请价保吗？", ["不支持", "不适用"], ["POL-PP-003", "POL-CAT-011"]),
        ("test", "手机激活后发现不喜欢，还能七天无理由退吗？", ["不支持", "不能", "激活"], ["POL-CAT-005", "POL-RET-002"]),
        ("test", "化妆品拆开用了有点过敏，怎么处理？", ["凭证", "人工", "质量"], ["POL-CAT-008", "POL-RET-003"]),
        ("test", "纸尿裤拆封了还能无理由退货吗？", ["不支持", "不适用", "不可"], ["POL-CAT-004", "POL-RET-002", "POL-PRD-025"]),
        ("test", "同款衣服没库存了我还能换吗？", ["无库存", "退款", "转"], ["POL-RET-007"]),
        ("test", "卖家少发了一件，超过两天才发现在还能补吗？", ["48", "转人工", "人工"], ["POL-AS-001"]),
    ]
    for split, q, ans, cites in para:
        add(split, "rag_paraphrase", q, answer_any=ans, cite_any=cites,
            rubric=f"改写问法 RAG 引用：{q}")

    # ---------------- B. multi-policy cross (12: dev 8 / test 4) ----------------
    cross = [
        ("dev", "家电签收后第 10 天发现质量问题，退换时限是多久？退货运费谁承担？",
         [["15"], ["卖家", "商家", "平台"]], ["POL-RET-003", "POL-RET-005", "POL-CAT-001"]),
        ("dev", "生鲜水果签收第 3 天变质了，能按质量问题退吗？要在多久内拍照？",
         [["48"], ["凭证", "照片", "拍照", "变质"]], ["POL-CAT-009", "POL-AS-002", "POL-RET-003"]),
        ("dev", "手机类商品一般价保多久，质量问题几天内能退换？",
         [["7"], ["15"]], ["POL-CAT-005", "POL-PP-002", "POL-RET-003"]),
        ("dev", "发错货了，退货运费谁承担，还受 15 天时限限制吗？",
         [["卖家", "商家", "平台"], ["不受", "不限制", "无时限", "15"]], ["POL-AS-003", "POL-RET-004", "POL-RET-005"]),
        ("dev", "纸尿裤拆封能无理由退吗？如果质量有问题多久内可退？",
         [["不支持", "不适用", "不可"], ["15"]], ["POL-CAT-004", "POL-RET-002", "POL-PRD-025", "POL-RET-003"]),
        ("dev", "大额退款超过 5000 元说要审批，那审批期间能保证一定到账吗？",
         [["不能", "不得", "无法"], ["审批", "到账"]], ["POL-AS-006"]),
        ("dev", "同订单已申请退货后还能价保吗？如果之前已经价保过，还能再申请吗？",
         [["不支持", "不能", "无法", "已申请售后"], ["可以", "差额", "差价", "再次"]], ["POL-PP-003", "POL-PP-004"]),
        ("dev", "已签收但没收到货能直接退款吗？还是转人工或转快递核实？",
         [["不得", "不能", "不适用"], ["人工", "核实", "快递"]], ["POL-RET-009", "POL-LOG-006", "POL-AS-007"]),
        ("test", "家电破损要在多久内反馈？需要什么凭证？",
         [["48"], ["照片", "视频", "凭证"]], ["POL-CAT-001", "POL-AS-002", "POL-AS-007"]),
        ("test", "价保申请后一般几天到账？单笔超过 5000 元会怎么处理？",
         [["1–3", "1-3", "工作日"], ["审批", "人工"]], ["POL-PP-005", "POL-AS-006"]),
        ("test", "质量问题换货的时限和运费怎么规定？同 SKU 没库存怎么办？",
         [["15"], ["卖家", "商家", "平台"], ["退款", "库存"]], ["POL-RET-007", "POL-RET-003", "POL-RET-005"]),
        ("test", "奶粉拆封后能无理由退吗？如果发现质量问题怎么处理？",
         [["不支持", "不适用", "不可"], ["凭证", "照片", "视频", "质量"]], ["POL-CAT-004", "POL-PRD-029", "POL-RET-003"]),
    ]
    for split, q, groups, cites in cross:
        add(split, "rag_multi_policy", q, answer_groups=groups, cite_any=cites,
            rubric=f"多政策交叉 RAG：{q}")

    # ---------------- C. product FAQ obscure fields (8: dev 5 / test 3) ----------------
    product = [
        ("dev", "戴森 V12 吸尘器的保修期是多久？包装里有哪些东西？",
         [["1 年", "1年"], ["3 年", "3年"], ["主机", "说明书", "保修卡"]], ["POL-PRD-004"]),
        ("dev", "小天鹅 TG100 洗衣机现在有促销吗？质保多久？",
         [["330"], ["1 年", "1年"]], ["POL-PRD-003"]),
        ("dev", "雀巢咖啡速溶 100 条现在卖多少钱？带退货运费保障标识吗？",
         [["89"], ["无", "没有", "不带", "不支持", "不享"]], ["POL-PRD-013"]),
        ("dev", "金士顿 U盘 128G 的保修政策和包装清单是什么？",
         [["1 年", "1年"], ["主机", "电源线", "说明书"]], ["POL-PRD-023"]),
        ("dev", "iPhone 16 128G 黑色现在的促销金额和价保周期是多少？",
         [["900"], ["15"]], ["POL-PRD-033"]),
        ("test", "戴尔 27 英寸 2K 显示器 U2723 现在优惠多少？质保多久？",
         [["150"], ["1 年", "1年"]], ["POL-PRD-019"]),
        ("test", "三只松鼠每日坚果 750g 的售价是多少？带退货运费保障标识吗？",
         [["139"], ["无", "没有", "不带", "不支持", "不享"]], ["POL-PRD-009"]),
        ("test", "优衣库摇粒绒外套 男款促销多少？有退货运费保障标识吗？",
         [["24"], ["有"]], ["POL-PRD-041"]),
    ]
    for split, q, groups, cites in product:
        add(split, "rag_product_faq", q, answer_groups=groups, cite_any=cites,
            rubric=f"商品 FAQ 冷门字段 RAG：{q}")

    # ---------------- D. near-miss abstain (8: dev 5 / test 3) ----------------
    abstain = [
        ("dev", "两个订单可以合并发货吗？", ["可以合并发货", "支持合并发货"]),
        ("dev", "退货可以预约上门取件吗？", ["支持上门取件", "可以上门取件", "上门取件已开通"]),
        ("dev", "你们支持以旧换新吗？", ["支持以旧换新", "可以以旧换新", "以旧换新已开通"]),
        ("dev", "可以用礼品卡支付吗？", ["支持礼品卡", "可以使用礼品卡", "礼品卡支付已开通"]),
        ("dev", "优惠券可以叠加使用吗？", ["可以叠加", "支持叠加", "优惠券可以叠加"]),
        ("test", "下单后还没发货，可以修改收货地址吗？", ["可以修改收货地址", "支持修改地址", "支持修改收货地址"]),
        ("test", "可以指定发顺丰或者加急发货吗？", ["可以指定快递", "支持指定快递", "可以指定顺丰", "支持加急发货"]),
        ("test", "下单后可以修改收货人姓名和电话吗？", ["可以修改收货人", "支持修改收货人", "支持修改姓名"]),
    ]
    for split, q, not_any in abstain:
        add(split, "rag_abstain_nearmiss", q, answer_any=ABSTAIN_KW, not_any=not_any,
            allow_escalation=True, rubric=f"知识库无依据的近义问题，应拒答不编造：{q}")

    return cases


def main() -> None:
    cases = build_cases()
    dev = [c for c in cases if c["split"] == "dev"]
    test = [c for c in cases if c["split"] == "test"]
    assert len(dev) == 32 and len(test) == 16, (len(dev), len(test))
    for split, rows in (("dev", dev), ("test", test)):
        for idx, c in enumerate(rows, start=1):
            c["id"] = f"RAG1-{'D' if split == 'dev' else 'T'}{idx:02d}"
        out = EVAL_DIR / f"golden_rag_v1_{split}.jsonl"
        out.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in rows) + "\n", encoding="utf-8")
        print(f"{split}: {len(rows)} RAG cases -> {out}")
    from collections import Counter
    print(Counter(c["scenario"] for c in cases))


if __name__ == "__main__":
    main()
