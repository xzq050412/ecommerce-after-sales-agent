"""Product catalog and fake users. Deterministic given a seeded RNG."""

from __future__ import annotations

import random

# (title, price in yuan)
CATALOG: dict[str, list[tuple[str, int]]] = {
    "家电": [
        ("美的变频空调 KFR-35GW 1.5匹 挂机", 3299),
        ("海尔双开门冰箱 BCD-501 501L", 2899),
        ("小天鹅滚筒洗衣机 TG100 10kg", 2199),
        ("戴森无绳吸尘器 V12 Detect Slim", 3499),
        ("九阳破壁机 Y1 1.75L", 899),
        ("格力空气循环扇 GDF-20", 399),
        ("小米电视 ES65 65英寸 4K", 3299),
        ("苏泊尔电饭煲 SF40 4L", 329),
    ],
    "食品饮料": [
        ("三只松鼠每日坚果 750g 30包", 139),
        ("伊利纯牛奶 250ml×24盒", 69),
        ("农夫山泉天然水 550ml×24瓶", 36),
        ("良品铺子猪肉脯 200g", 29),
        ("雀巢咖啡速溶 100条", 89),
        ("五常大米 5kg", 79),
        ("蒙牛特仑苏 250ml×12", 65),
        ("奥利奥饼干家庭装 388g", 25),
    ],
    "电脑办公": [
        ("联想小新 Pro 16 笔记本电脑 R7 32G 1T", 5499),
        ("罗技 MX Master 3S 无线鼠标", 699),
        ("戴尔 27英寸 2K 显示器 U2723", 2999),
        ("Keychron K8 机械键盘 87键", 499),
        ("惠普激光打印机 M232dw", 1399),
        ("华为 MatePad 11.5 平板 8+128", 1999),
        ("金士顿 U盘 128G", 69),
        ("绿联雷电4扩展坞 11合1", 399),
    ],
    "母婴": [
        ("帮宝适一级帮纸尿裤 L码 54片", 129),
        ("爱他美卓萃 3段 800g 奶粉", 328),
        ("贝亲宽口径玻璃奶瓶 240ml", 89),
        ("好奇金装拉拉裤 XL 44片", 109),
        ("惠氏启赋 3段 900g", 359),
        ("巴布豆婴儿湿巾 80抽×6", 49),
        ("可优比婴儿推车 KUB-360", 899),
        ("世喜硅胶软勺 2支装", 39),
    ],
    "手机": [
        ("iPhone 16 128G 黑色", 5999),
        ("华为 Mate 70 256G", 5499),
        ("小米 15 12+256", 4499),
        ("vivo X200 12+256", 4299),
        ("OPPO Find X8 16+512", 4999),
        ("荣耀 Magic7 12+256", 4499),
        ("一加 Ace 5 16+512", 2999),
        ("Redmi K80 12+256", 2499),
    ],
    "服饰": [
        ("优衣库摇粒绒外套 男款", 199),
        ("波司登轻薄羽绒服 女款", 899),
        ("南极人保暖内衣套装 男款", 89),
        ("海澜之家纯棉T恤 3件装", 129),
        ("蕉内男士抗菌内裤 3条装", 99),
        ("蕉下防晒衣 女款", 149),
        ("李宁运动卫衣 男女同款", 229),
        ("浪莎女士纯棉袜 5双装", 39),
    ],
    "家居": [
        ("富安娜全棉四件套 1.8m", 399),
        ("乐扣乐扣玻璃保鲜盒 6件套", 89),
        ("全友乳胶枕 标准款", 169),
        ("摩飞多功能料理锅 MR9088", 499),
        ("京东京造记忆棉床垫 1.8m", 1299),
        ("太力真空压缩收纳袋 10件装", 49),
    ],
    "美妆": [
        ("欧莱雅紫熨斗眼霜 30ml", 329),
        ("兰蔻小黑瓶精华 50ml", 899),
        ("雅诗兰黛 DW 粉底液 30ml", 429),
        ("完美日记口红套装", 99),
        ("薇诺娜舒敏保湿特护霜 50g", 189),
        ("珂拉琪空气唇釉", 79),
    ],
    "生鲜": [
        ("智利车厘子 JJ级 2.5kg", 249),
        ("阳澄湖大闸蟹 4对装", 399),
        ("丹东草莓 2斤装", 79),
        ("内蒙古锡林郭勒羊肉卷 1kg", 109),
        ("挪威三文鱼刺身 500g", 139),
    ],
    "定制": [
        ("定制实木书桌 1.4m", 1599),
        ("定制衬衫 纯棉商务款", 299),
        ("定制照片书 精装 20页", 129),
        ("定制刻字保温杯 500ml", 89),
    ],
    "黄金": [
        ("周大福足金吊坠 3g", 2399),
        ("老庙黄金足金戒指 5g", 3999),
        ("投资金条 10g", 6899),
    ],
}

# 已拆封密封 / 贴身 / 数字商品类：不支持 7 天无理由
SEALED_TITLES = {
    "蕉内男士抗菌内裤 3条装",
    "浪莎女士纯棉袜 5双装",
    "完美日记口红套装",
    "珂拉琪空气唇釉",
    "帮宝适一级帮纸尿裤 L码 54片",
    "好奇金装拉拉裤 XL 44片",
}

# 商品带"N 天价保"标识（覆盖品类默认周期）
PRICE_PROTECTION_MARKERS = {
    "戴森无绳吸尘器 V12 Detect Slim": 90,
    "iPhone 16 128G 黑色": 15,
    "美的变频空调 KFR-35GW 1.5匹 挂机": 180,
    "兰蔻小黑瓶精华 50ml": 30,
}

SPEC_HINTS: dict[str, str] = {
    "家电": "规格：见商品详情页参数表；包装清单：主机、说明书、保修卡；质保：整机 1 年、主要部件 3 年。大家电含送装服务。",
    "食品饮料": "规格：见包装标注；保质期：见包装；储存方式：阴凉干燥处保存；生产日期：近 3 个月内。",
    "电脑办公": "规格：见商品详情页参数表；包装清单：主机、电源线、说明书；质保：全国联保 1 年。",
    "母婴": "规格：见包装标注；适用年龄：见包装；正品保障，支持扫码验真；贴身用品拆封后不支持无理由退货。",
    "手机": "规格：见商品详情页参数表；包装清单：手机、充电器、数据线、说明书；全国联保 1 年。",
    "服饰": "面料：见水洗标；尺码：标准码；贴身衣物拆封后不支持无理由退货。",
    "家居": "材质：见商品详情页参数表；包装清单：见详情页；质保：1 年。",
    "美妆": "规格：见包装标注；保质期：3 年；化妆品拆封后不支持无理由退货。",
    "生鲜": "规格：见包装标注；储存方式：冷藏/冷冻；生鲜易腐商品不支持 7 天无理由退货，坏果/变质可按质量问题申请赔付。",
    "定制": "定制商品：按订单规格生产；定制类商品不支持 7 天无理由退货；质量问题可在签收 15 日内申请退换。",
    "黄金": "材质：足金；含证书与包装；黄金投资类商品不支持价保；非质量问题不支持无理由退货。",
}

SURNAMES = ["王", "李", "张", "刘", "陈", "杨", "黄", "赵", "吴", "周", "徐", "孙", "马", "朱", "胡", "郭", "何", "高", "林", "罗"]
GIVEN = ["伟", "芳", "娜", "敏", "静", "磊", "洋", "艳", "勇", "军", "杰", "娟", "涛", "明", "超", "秀英", "霞", "平", "刚", "桂英", "子涵", "雨桐", "浩然", "欣怡"]


def build_products(rng: random.Random) -> list[dict]:
    """Build 72 product rows with category attributes, promos and flags."""
    products: list[dict] = []
    idx = 0
    for category, entries in CATALOG.items():
        for title, yuan_price in entries:
            idx += 1
            price_cents = yuan_price * 100
            is_fresh = category == "生鲜"
            is_custom = category == "定制"
            is_sealed = title in SEALED_TITLES
            excluded = category == "黄金"
            # 约 30% 商品当前有促销（价保"申请时基准价"用）
            promo_ratio = rng.choice([0.0, 0.0, 0.0, 0.0, 0.05, 0.08, 0.1, 0.12, 0.15])
            current_promo = 0
            if promo_ratio > 0 and not excluded:
                current_promo = int(round(price_cents * promo_ratio / 100.0)) * 100
            covered = rng.random() < 0.28 and not is_fresh and not is_custom
            products.append(
                {
                    "id": f"SKU-{idx:04d}",
                    "title": title,
                    "category": category,
                    "description": f"{title}。{SPEC_HINTS[category]}",
                    "unit_price_cents": price_cents,
                    "current_promo_cents": current_promo,
                    "is_fresh": is_fresh,
                    "is_custom": is_custom,
                    "is_sealed": is_sealed,
                    "no_reason_excluded": excluded,
                    "return_shipping_covered": covered,
                    "price_protection_days": PRICE_PROTECTION_MARKERS.get(title),
                    "price_protection_excluded": excluded,
                    "stock": rng.randint(5, 300),
                }
            )
    return products


def build_users(rng: random.Random, n: int = 50) -> list[dict]:
    from datetime import datetime

    users: list[dict] = []
    used_names: set[str] = set()
    carriers = ["顺丰", "京东物流", "中通", "圆通"]
    for i in range(1, n + 1):
        while True:
            name = rng.choice(SURNAMES) + rng.choice(GIVEN) + (rng.choice(GIVEN) if rng.random() < 0.5 else "")
            if name not in used_names:
                used_names.add(name)
                break
        prefs: dict = {}
        roll = rng.random()
        if roll < 0.2:
            prefs["preferred_carrier"] = rng.choice(carriers)
        elif roll < 0.3:
            prefs["contact_time"] = "20:00-22:00"
        elif roll < 0.38:
            prefs["prefer_mail"] = False
        phone = "1" + rng.choice("3589") + "".join(str(rng.randint(0, 9)) for _ in range(9))
        users.append(
            {
                "id": f"U-{i:04d}",
                "name": name,
                "phone": phone,
                "preferences": prefs,
                "created_at": datetime(2025, rng.randint(1, 12), rng.randint(1, 28), 10, 0, 0),
            }
        )
    return users
