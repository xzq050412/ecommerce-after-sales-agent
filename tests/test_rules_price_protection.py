from conftest import order_with_tag

from as_agent.domain.money import div_round_half_up
from as_agent.domain.rules import calc_price_protection_quote, price_protection_days
from as_agent.seed import policies as P


def _expected_diff(order) -> int:
    total = 0
    for it in order.items:
        base_order = div_round_half_up(it.after_promo_cents, it.qty)
        base_now = max(0, it.product.unit_price_cents - it.product.current_promo_cents)
        total += max(0, base_order - base_now) * it.qty
    return total


def test_eligible_7d_matches_formula(session):
    order = order_with_tag(session, "pp_eligible_7d")
    q = calc_price_protection_quote(session, order.id)
    assert q["eligible"] is True and q["reason_code"] == "ok"
    assert q["amount_cents"] == _expected_diff(order) > 0
    assert q["requires_approval"] is False
    assert P.POL_PP_FORMULA in q["policy_refs"] and P.POL_PP_PERIOD in q["policy_refs"]
    for row in q["items"]:
        assert row["price_protection_days"] == 7
        assert row["within_period"] is True


def test_eligible_30d_appliance(session):
    order = order_with_tag(session, "pp_eligible_30d")
    assert all(it.product.category == "家电" for it in order.items)
    q = calc_price_protection_quote(session, order.id)
    assert q["eligible"] is True
    assert q["amount_cents"] == _expected_diff(order)
    assert q["items"][0]["price_protection_days"] == 30


def test_marker_overrides_category_period(session):
    order = order_with_tag(session, "pp_marker")
    q = calc_price_protection_quote(session, order.id)
    assert q["eligible"] is True
    assert q["items"][0]["price_protection_days"] >= 60
    assert q["items"][0]["price_protection_days"] == price_protection_days(order.items[0].product)


def test_expired_limited_gold(session):
    q = calc_price_protection_quote(session, order_with_tag(session, "pp_expired").id)
    assert q["eligible"] is False and q["reason_code"] == "out_of_window"

    q = calc_price_protection_quote(session, order_with_tag(session, "pp_limited").id)
    assert q["eligible"] is False and q["reason_code"] == "not_supported_promo"

    q = calc_price_protection_quote(session, order_with_tag(session, "pp_gold").id)
    assert q["eligible"] is False and q["reason_code"] == "not_supported_category"


def test_already_protected_deducts_previous_amount(session):
    order = order_with_tag(session, "pp_already")
    q = calc_price_protection_quote(session, order.id)
    assert q["eligible"] is True
    assert q["already_protected_cents"] > 0
    assert q["amount_cents"] == _expected_diff(order) - q["already_protected_cents"]
    assert q["amount_cents"] == 300  # 生成器规则：剩余差价恰好 3 元
    assert P.POL_PP_REPEAT in q["policy_refs"]


def test_no_difference_and_existing_aftersale(session):
    q = calc_price_protection_quote(session, order_with_tag(session, "pp_no_drop").id)
    assert q["eligible"] is False and q["reason_code"] == "no_difference"

    q = calc_price_protection_quote(session, order_with_tag(session, "pp_has_aftersale").id)
    assert q["eligible"] is False and q["reason_code"] == "aftersale_exists"


def test_misc_invalid_states(session):
    q = calc_price_protection_quote(session, "ORD-NOPE")
    assert q["eligible"] is False and q["reason_code"] == "order_not_found"

    q = calc_price_protection_quote(session, order_with_tag(session, "cancelled").id)
    assert q["eligible"] is False and q["reason_code"] == "invalid_state"

    q = calc_price_protection_quote(session, order_with_tag(session, "pickup_timeout").id)
    assert q["eligible"] is False and q["reason_code"] == "not_signed"
