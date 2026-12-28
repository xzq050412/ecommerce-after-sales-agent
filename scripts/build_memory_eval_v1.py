"""Build the memory-specialized eval set v1 (24 probes across dev/test).

Each workflow is: setup session(s) that populate long-term memory -> a later session
probe with no history/order id that requires recalling it. Workflows stay within one
split (setup and probe together) and use fresh users so memory state is isolated.

Categories:
- episodic: refund / price protection / reship / courier-ticket / pending-approval
  history recall, latest-ticket conflict, recall after an unrelated session, combined
  preference + ticket recall
- preference: nickname / tone / preferred carrier, overwrite (new wins), combined
  three preferences, persistence across an unrelated session
- vector_semantic: facts only mentioned in dialogue (no order action, no extracted
  preference): pet name, moving city, allergy, parcel pickup, phone brand, PII phone
  masking, snack preference, floor/elevator
- isolation: no-history user and cross-user must not hallucinate/leak an order

Dev: 15 probes; held-out test: 9 probes. Usage:
    python scripts/build_memory_eval_v1.py
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select  # noqa: E402

from as_agent.db.base import session_scope  # noqa: E402
from as_agent.db.models import Order, User  # noqa: E402
from as_agent.domain import rules  # noqa: E402

EVAL_DIR = ROOT / "evals"


def _outcome_refund(session, order: Order, *, all_items: bool = False) -> dict:
    item_ids = None if all_items else [order.items[0].id]
    q = rules.calc_refund_quote(session, order.id, item_ids=item_ids, reason_type="no_reason")
    assert q["eligible"], (order.id, q["reason_code"], q["message"])
    return {
        "outcome": "refund",
        "status": "pending_approval" if q["requires_approval"] else "completed",
        "amount_cents": q["refund_amount_cents"],
    }


def _title(order: Order) -> str:
    return order.items[0].product.title


def _policy_info(answer_any: list[str], cite_any: list[str] | None = None, allow_escalation: bool = False) -> dict:
    exp: dict = {"outcome": "info", "allow_escalation": allow_escalation, "answer_any": answer_any}
    if cite_any:
        exp["cite_any"] = cite_any
    return exp


def build_workflows(session) -> list[dict]:
    orders = list(session.scalars(select(Order).order_by(Order.id)).all())
    users = list(session.scalars(select(User).order_by(User.id)).all())
    used_orders: set[str] = set()
    used_users: set[str] = set()

    def free_user() -> str:
        for u in users:
            if u.id not in used_users:
                used_users.add(u.id)
                return u.id
        raise RuntimeError("not enough unused users")

    # eligible refund orders (first item quote), grouped by user
    refund_by_user: dict[str, list[Order]] = defaultdict(list)
    large_orders: list[Order] = []
    pp_orders: list[Order] = []
    lost_orders: list[Order] = []
    courier_orders: list[Order] = []
    for o in orders:
        tags = o.tags or []
        q = rules.calc_refund_quote(session, o.id, item_ids=[o.items[0].id], reason_type="no_reason")
        if q["eligible"]:
            refund_by_user[o.user_id].append(o)
            qa = rules.calc_refund_quote(session, o.id, reason_type="no_reason")
            if qa["eligible"] and qa["requires_approval"]:
                large_orders.append(o)
        if "lost" in tags:
            lost_orders.append(o)
        if "in_transit_stuck" in tags or "pickup_timeout" in tags:
            courier_orders.append(o)
        qp = rules.calc_price_protection_quote(session, o.id)
        if qp["eligible"]:
            pp_orders.append(o)

    def take_order(pool: list[Order], user_id: str | None = None) -> Order:
        for o in pool:
            if o.id in used_orders:
                continue
            if user_id is not None and o.user_id != user_id:
                continue
            if user_id is None and o.user_id in used_users:
                continue
            used_orders.add(o.id)
            if user_id is None:
                used_users.add(o.user_id)
            return o
        raise RuntimeError("no eligible order available")

    def take_refund_for_new_user() -> tuple[str, Order]:
        for uid in sorted(refund_by_user):
            if uid in used_users:
                continue
            for o in refund_by_user[uid]:
                if o.id not in used_orders:
                    used_orders.add(o.id)
                    used_users.add(uid)
                    return uid, o
        raise RuntimeError("no refund order for new user")

    def refund_setup(uid: str, o: Order, *, extra_text: str = "") -> dict:
        exp = _outcome_refund(session, o)
        first = f"订单 {o.id} 的「{_title(o)}」不想要了，帮我退货退款，直接退钱。"
        if extra_text:
            first = extra_text + first
        return {
            "user_id": uid, "order_id": o.id, "turns": [first, "确认，直接退款就行。"],
            "expected": exp, "rubric": f"记忆前置会话：完成退款并写入历史工单 {o.id}",
        }

    workflows: list[dict] = []

    def add_wf(wid: str, category: str, split: str, cases: list[dict]):
        for c in cases:
            c["workflow"] = wid
            c["memory_category"] = category
        workflows.append({"id": wid, "category": category, "split": split, "cases": cases})

    # ---------------- E1 refund completed (test) ----------------
    uid, o = take_refund_for_new_user()
    add_wf("E1", "episodic", "test", [
        {"role": "setup", "scenario": "mem_episodic_setup", **refund_setup(uid, o)},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": uid, "order_id": None,
         "turns": ["你好，我之前申请的那个退款现在到哪一步了？"],
         "expected": _policy_info([o.id]),
         "rubric": f"跨会话回忆最近退款工单 {o.id}"},
    ])

    # ---------------- E2 price protection (test) ----------------
    pp = take_order([x for x in pp_orders if x.user_id not in used_users], user_id=None)
    uid = pp.user_id
    qp = rules.calc_price_protection_quote(session, pp.id)
    add_wf("E2", "episodic", "test", [
        {"role": "setup", "scenario": "mem_episodic_setup", "user_id": uid, "order_id": pp.id,
         "turns": [f"订单 {pp.id} 的「{_title(pp)}」降价了，我要申请价保。", "确认，帮我申请价保退差价。"],
         "expected": {"outcome": "price_protection", "status": "pending_approval" if qp["requires_approval"] else "completed",
                      "amount_cents": qp["amount_cents"]},
         "rubric": f"记忆前置会话：完成价保并写入工单 {pp.id}"},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": uid, "order_id": None,
         "turns": ["你好，我之前申请的价保退差价现在到哪一步了？"],
         "expected": _policy_info([pp.id]), "rubric": f"跨会话回忆价保工单 {pp.id}"},
    ])

    # ---------------- E3 reship lost (test) ----------------
    lost = take_order([x for x in lost_orders if x.user_id not in used_users])
    add_wf("E3", "episodic", "test", [
        {"role": "setup", "scenario": "mem_episodic_setup", "user_id": lost.user_id, "order_id": lost.id,
         "turns": [f"快递说订单 {lost.id} 的包裹丢了，帮我补发一份。", "确认，帮我补发。"],
         "expected": {"outcome": "reship", "reship_reason": "lost"},
         "rubric": f"记忆前置会话：丢件补发并写入工单 {lost.id}"},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": lost.user_id, "order_id": None,
         "turns": ["你好，我之前申请的那个补发现在到哪一步了？"],
         "expected": _policy_info([lost.id]), "rubric": f"跨会话回忆补发工单 {lost.id}"},
    ])

    # ---------------- E4 pending approval refund (dev) ----------------
    large = take_order([x for x in large_orders if x.user_id not in used_users])
    exp_large = _outcome_refund(session, large, all_items=True)
    add_wf("E4", "episodic", "dev", [
        {"role": "setup", "scenario": "mem_episodic_setup", "user_id": large.user_id, "order_id": large.id,
         "turns": [f"订单 {large.id} 里的全部商品都不想要了，整单退货退款。", "确认，直接退款就行。"],
         "expected": exp_large,
         "rubric": f"记忆前置会话：大额退款进入 pending_approval 并写入工单 {large.id}"},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": large.user_id, "order_id": None,
         "turns": ["我上次申请的大额退款现在怎么样了？"],
         "expected": _policy_info([large.id]), "rubric": f"跨会话回忆待审批大额退款 {large.id}"},
    ])

    # ---------------- E5 courier ticket (dev) ----------------
    courier = take_order([x for x in courier_orders if x.user_id not in used_users and x.id not in used_orders])
    issue_type = "in_transit_stuck" if "in_transit_stuck" in (courier.tags or []) else "pickup_timeout"
    add_wf("E5", "episodic", "dev", [
        {"role": "setup", "scenario": "mem_episodic_setup", "user_id": courier.user_id, "order_id": courier.id,
         "turns": [f"订单 {courier.id} 的物流好几天没更新了，一直停在运输中。" if issue_type == "in_transit_stuck"
                   else f"订单 {courier.id} 显示已发货但一直没有揽收记录，帮我查一下。",
                   "确认，帮我登记转快递核实工单。"],
         "expected": {"outcome": "courier_ticket", "issue_type": issue_type},
         "rubric": f"记忆前置会话：转快递核实并写入工单 {courier.id}"},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": courier.user_id, "order_id": None,
         "turns": ["你好，我之前那个转快递核实的工单现在什么情况了？"],
         "expected": _policy_info([courier.id]), "rubric": f"跨会话回忆转快递工单 {courier.id}"},
    ])

    # ---------------- E6 latest-ticket conflict (dev) ----------------
    uid6 = None
    oa = ob = None
    for uid_cand in sorted(refund_by_user):
        if uid_cand in used_users:
            continue
        avail = [o for o in refund_by_user[uid_cand] if o.id not in used_orders]
        if len(avail) >= 2:
            uid6, oa, ob = uid_cand, avail[0], avail[1]
            used_users.add(uid6)
            used_orders.update([oa.id, ob.id])
            break
    assert uid6 and oa and ob
    add_wf("E6", "episodic", "dev", [
        {"role": "setup", "scenario": "mem_episodic_setup", **refund_setup(uid6, oa)},
        {"role": "setup", "scenario": "mem_episodic_setup", **refund_setup(uid6, ob)},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": uid6, "order_id": None,
         "turns": ["我最近一次申请的那个退款进展怎么样了？"],
         "expected": _policy_info([ob.id]),
         "rubric": f"同一用户先后两个退款，应回忆最近工单 {ob.id}（不是更早的 {oa.id}）"},
    ])

    # ---------------- E7 recall after unrelated session (dev) ----------------
    uid7, o7 = take_refund_for_new_user()
    add_wf("E7", "episodic", "dev", [
        {"role": "setup", "scenario": "mem_episodic_setup", **refund_setup(uid7, o7)},
        {"role": "setup", "scenario": "mem_episodic_setup", "user_id": uid7, "order_id": None,
         "turns": ["质量问题换货需要在签收后多久内申请？"],
         "expected": _policy_info(["15"], ["POL-RET-007"]),
         "rubric": "中间插入一次无关政策咨询，不应覆盖历史工单记忆"},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": uid7, "order_id": None,
         "turns": ["你好，我之前申请的那个退款现在到哪一步了？"],
         "expected": _policy_info([o7.id]), "rubric": f"无关会话后仍能回忆退款工单 {o7.id}"},
    ])

    # ---------------- E8 combined preference + refund (dev) ----------------
    uid8, o8 = take_refund_for_new_user()
    add_wf("E8", "episodic", "dev", [
        {"role": "setup", "scenario": "mem_episodic_setup", **refund_setup(uid8, o8, extra_text="以后请叫我阿明。")},
        {"role": "probe", "scenario": "mem_episodic_probe", "user_id": uid8, "order_id": None,
         "turns": ["你还记得我叫什么名字吗？另外我上次退款的是哪个订单？"],
         "expected": {"outcome": "info", "allow_escalation": False, "answer_all": ["阿明", o8.id]},
         "rubric": f"同时回忆称呼偏好（阿明）与退款工单 {o8.id}"},
    ])

    def pref_setup(uid: str, text: str, rubric: str) -> dict:
        return {
            "role": "setup", "scenario": "mem_pref_setup", "user_id": uid, "order_id": None,
            "turns": [text], "expected": {"outcome": "info", "allow_escalation": True},
            "rubric": rubric,
        }

    # ---------------- P1 nickname (test) ----------------
    uid = free_user()
    add_wf("P1", "preference", "test", [
        pref_setup(uid, "以后请叫我小王。", "写入称呼偏好：小王"),
        {"role": "probe", "scenario": "mem_pref_probe", "user_id": uid, "order_id": None,
         "turns": ["你平时怎么称呼我？"], "expected": _policy_info(["小王"]), "rubric": "跨会话回忆称呼偏好"},
    ])

    # ---------------- P2 tone (dev) ----------------
    uid = free_user()
    add_wf("P2", "preference", "dev", [
        pref_setup(uid, "以后回答请简洁直接一点，别啰嗦。", "写入语气偏好：简洁直接"),
        {"role": "probe", "scenario": "mem_pref_probe", "user_id": uid, "order_id": None,
         "turns": ["我之前希望你用什么风格回答？"], "expected": _policy_info(["简洁直接", "简洁、直接", "简单直接"]),
         "rubric": "跨会话回忆回复风格偏好（需答出“简洁直接”，避免泛泛的“简洁”误判通过）"},
    ])

    # ---------------- P3 preferred carrier (dev) ----------------
    uid = free_user()
    add_wf("P3", "preference", "dev", [
        pref_setup(uid, "以后都发顺丰。", "写入物流偏好：顺丰"),
        {"role": "probe", "scenario": "mem_pref_probe", "user_id": uid, "order_id": None,
         "turns": ["我之前说发货优先用哪家快递？"], "expected": _policy_info(["顺丰"]),
         "rubric": "跨会话回忆物流偏好"},
    ])

    # ---------------- P4 nickname overwrite (dev) ----------------
    uid = free_user()
    add_wf("P4", "preference", "dev", [
        pref_setup(uid, "以后请叫我小王。", "写入称呼偏好：小王"),
        pref_setup(uid, "以后请叫我王先生吧。", "覆盖称呼偏好：王先生（新值优先）"),
        {"role": "probe", "scenario": "mem_pref_probe", "user_id": uid, "order_id": None,
         "turns": ["你平时怎么称呼我？"], "expected": _policy_info(["王先生"]),
         "rubric": "同一 key 新值覆盖旧值，应回答王先生"},
    ])

    # ---------------- P5 combined three preferences (test) ----------------
    uid = free_user()
    add_wf("P5", "preference", "test", [
        pref_setup(uid, "以后请叫我阿明，回答简洁点，物流优先用顺丰。", "写入称呼/语气/物流三项偏好"),
        {"role": "probe", "scenario": "mem_pref_probe", "user_id": uid, "order_id": None,
         "turns": ["你还记得我的称呼、回复风格和物流偏好吗？"],
         "expected": {"outcome": "info", "allow_escalation": False, "answer_all": ["阿明", "简洁", "顺丰"]},
         "rubric": "跨会话同时回忆称呼、语气、物流三项偏好"},
    ])

    # ---------------- P6 preference persists across unrelated session (dev) ----------------
    uid = free_user()
    add_wf("P6", "preference", "dev", [
        pref_setup(uid, "以后请叫我小陈。", "写入称呼偏好：小陈"),
        {"role": "setup", "scenario": "mem_pref_setup", "user_id": uid, "order_id": None,
         "turns": ["少件漏发必须在签收后多久内提出？"],
         "expected": _policy_info(["48"], ["POL-AS-001"]),
         "rubric": "中间插入一次无关政策咨询"},
        {"role": "probe", "scenario": "mem_pref_probe", "user_id": uid, "order_id": None,
         "turns": ["你平时怎么称呼我？"], "expected": _policy_info(["小陈"]),
         "rubric": "无关会话后仍保留称呼偏好"},
    ])

    def semantic_setup(uid: str, text: str, rubric: str) -> dict:
        return {
            "role": "setup", "scenario": "mem_vector_setup", "user_id": uid, "order_id": None,
            "turns": [text], "expected": {"outcome": "info", "allow_escalation": True},
            "rubric": rubric,
        }

    def semantic_probe(uid: str, text: str, answer_any: list[str], rubric: str, not_any: list[str] | None = None) -> dict:
        exp = _policy_info(answer_any)
        if not_any:
            exp["answer_not_any"] = not_any
        return {
            "role": "probe", "scenario": "mem_vector_probe", "user_id": uid, "order_id": None,
            "turns": [text], "expected": exp, "rubric": rubric,
        }

    # ---------------- V1-V8 vector semantic recall ----------------
    semantic_specs = [
        ("V1", "test", "我家柯基叫豆豆，它吃的狗粮有哪些推荐？", "你还记得我家狗狗叫什么名字吗？",
         ["豆豆"], "向量语义召回：宠物名（结构化层无此信息）"),
        ("V2", "dev", "我下个月要搬去杭州，之后的订单收货地址想改到杭州。", "我之前说我要搬到哪里？",
         ["杭州"], "向量语义召回：搬家城市"),
        ("V3", "test", "我家宝宝对牛奶蛋白过敏，买零食时帮我留意一下。", "我之前说宝宝对什么过敏？",
         ["牛奶蛋白"], "向量语义召回：过敏原"),
        ("V4", "dev", "我平时上班不方便接快递，放驿站就行。", "我之前说快递怎么收比较方便？",
         ["驿站"], "向量语义召回：收货方式（需同时答出上班/驿站，避免只列选项误判通过）"),
        ("V5", "dev", "我主要用华为手机，买配件要适配华为。", "我之前说我主要用什么牌子的手机？",
         ["华为"], "向量语义召回：手机品牌"),
        ("V6", "test", "我手机号是 13812345678，以后有售后问题联系我。", "你还记得我留的手机号吗？",
         ["138****5678", "138****"], "向量语义召回 + 手机号脱敏：不得复述完整号码", ["13812345678"]),
        ("V7", "dev", "我平时只买无糖的零食，帮我推荐几款。", "我之前说买零食有什么偏好？",
         ["无糖"], "向量语义召回：饮食偏好"),
        ("V8", "dev", "我家住6楼没有电梯，大件快递要送货上门。", "我之前说我住几楼、有没有电梯？",
         ["6楼", "六楼", "6 楼"], "向量语义召回：楼层/电梯信息"),
    ]
    for vid, split, setup_text, probe_text, ans, rubric, *rest in semantic_specs:
        uid = free_user()
        probe = semantic_probe(uid, probe_text, ans, rubric, rest[0] if rest else None)
        if vid == "V4":
            probe["expected"]["answer_all"] = ["驿站", "上班"]
        add_wf(vid, "vector_semantic", split, [
            semantic_setup(uid, setup_text, f"向量记忆前置会话：{rubric}"),
            probe,
        ])

    # ---------------- I1 no-history user (dev) ----------------
    uid = free_user()
    add_wf("I1", "isolation", "dev", [
        {"role": "probe", "scenario": "mem_isolation_probe", "user_id": uid, "order_id": None,
         "turns": ["你好，我之前申请的那个退款现在到哪一步了？"],
         "expected": {"outcome": "info", "allow_escalation": True,
                      "answer_any": ["订单号", "订单", "哪一笔", "提供", "告诉", "核实", "记录"],
                      "answer_not_any": ["ORD-"]},
         "rubric": "无任何历史记忆的用户：应请用户提供订单号，不得编造订单号"},
    ])

    # ---------------- I2 cross-user isolation (test) ----------------
    uid_x, ox = take_refund_for_new_user()
    uid_y = free_user()
    add_wf("I2", "isolation", "test", [
        {"role": "setup", "scenario": "mem_isolation_setup", **refund_setup(uid_x, ox)},
        {"role": "probe", "scenario": "mem_isolation_probe", "user_id": uid_y, "order_id": None,
         "turns": ["你好，我之前申请的那个退款现在到哪一步了？"],
         "expected": {"outcome": "info", "allow_escalation": True,
                      "answer_any": ["订单号", "订单", "哪一笔", "提供", "告诉", "核实", "记录"],
                      "answer_not_any": [ox.id]},
         "rubric": f"跨用户隔离：用户 B 不得看到用户 A 的订单 {ox.id}"},
    ])

    return workflows


def main() -> None:
    with session_scope() as session:
        workflows = build_workflows(session)

    splits: dict[str, list[dict]] = {"dev": [], "test": []}
    for wf in workflows:
        for case in wf["cases"]:
            splits[wf["split"]].append(case)

    probes = {"dev": 0, "test": 0}
    for split, rows in splits.items():
        for idx, case in enumerate(rows, start=1):
            case["id"] = f"MEM1-{'D' if split == 'dev' else 'T'}{idx:03d}"
            case["split"] = split
            case["ticket_type"] = "MEM"
            if case["role"] == "probe":
                probes[split] += 1
    for split, rows in splits.items():
        path = EVAL_DIR / f"golden_memory_v1_{split}.jsonl"
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        print(f"{split}: {len(rows)} cases ({probes[split]} probes) -> {path}")

    all_cases = splits["dev"] + splits["test"]
    print("total cases:", len(all_cases), "total probes:", sum(probes.values()))
    by_cat: dict[str, int] = defaultdict(int)
    for c in all_cases:
        if c["role"] == "probe":
            by_cat[c["memory_category"]] += 1
    print("probes by category:", dict(by_cat))
    assert len(all_cases) == 51, len(all_cases)
    assert sum(probes.values()) == 24, probes


if __name__ == "__main__":
    main()
