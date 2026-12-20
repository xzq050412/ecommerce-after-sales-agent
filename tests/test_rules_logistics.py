from conftest import order_with_tag

from as_agent.domain.rules import get_logistics_summary


def _codes(session, tag):
    order = order_with_tag(session, tag)
    summary = get_logistics_summary(session, order.id)
    assert summary is not None
    return [a["code"] for a in summary["anomalies"]], summary


def test_unshipped_threshold(session):
    codes, summary = _codes(session, "unshipped_48h_plus")
    assert codes == ["unshipped_48h"]
    assert summary["shipped"] is False

    codes, _ = _codes(session, "unshipped_under_48h")
    assert codes == []


def test_pickup_timeout(session):
    codes, summary = _codes(session, "pickup_timeout")
    assert codes == ["pickup_timeout_72h"]
    assert summary["shipped"] is True and summary["signed"] is False


def test_in_transit_stuck(session):
    codes, summary = _codes(session, "in_transit_stuck")
    assert codes == ["in_transit_stuck_5d"]
    assert summary["last_event_code"] == "in_transit"


def test_lost_confirmed(session):
    codes, summary = _codes(session, "lost")
    assert codes == ["lost_confirmed"]
    assert summary["last_event_code"] == "lost"


def test_delivery_failed_three_times(session):
    codes, summary = _codes(session, "delivery_failed")
    assert codes == ["delivery_failed_3x"]
    assert summary["last_event_code"] == "delivery_failed"


def test_normal_and_signed_not_received_have_no_anomaly(session):
    codes, summary = _codes(session, "normal")
    assert codes == []
    assert summary["signed"] is True

    codes, summary = _codes(session, "signed_not_received")
    assert codes == []
    assert summary["signed"] is True  # 规则引擎不臆断，由政策/转人工处理


def test_unknown_order(session):
    assert get_logistics_summary(session, "ORD-NOPE") is None
