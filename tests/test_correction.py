from as_agent.agent.verifier import check_final_answer
from as_agent.memory import experience as exp_store


def _codes(issues):
    return [i.code for i in issues]


def test_verifier_detects_promised_escalation_without_tool():
    issues = check_final_answer("已为您转接人工专员，请稍候。", tool_results=[{"name": "get_order", "ok": True}])
    assert "escalation_not_executed" in _codes(issues)
    # no false positive when escalate_ticket actually succeeded
    issues = check_final_answer("已为您转接人工专员。", tool_results=[{"name": "escalate_ticket", "ok": True}])
    assert not issues
    # plain policy explanation about handing off is not a promise of having done it
    issues = check_final_answer("这类问题需要转人工核实，您是否同意？", tool_results=[])
    assert not issues


def test_verifier_detects_action_claim_without_write_tool():
    issues = check_final_answer("已为您办理退款，¥499.00 将原路退回。", tool_results=[{"name": "calc_refund_quote", "ok": True}])
    assert "action_claim_without_tool" in _codes(issues)
    # failed writes do not count as executed
    issues = check_final_answer(
        "已为您办理退款。", tool_results=[{"name": "create_refund", "ok": False}]
    )
    assert "action_claim_without_tool" in _codes(issues)
    # successful write clears the issue
    issues = check_final_answer(
        "已为您办理退款。", tool_results=[{"name": "create_refund", "ok": True}]
    )
    assert not issues


def test_verifier_clean_answer_has_no_issue():
    answer = "经核实该订单符合七天无理由退货条件，可退 ¥499.00（依据：POL-RET-001）。请确认是否执行退款？"
    assert check_final_answer(answer, tool_results=[{"name": "calc_refund_quote", "ok": True}]) == []


def test_experience_store_record_find_and_reinforce(fresh_db):
    assert exp_store.find_experiences("upstream_timeout", "get_logistics") == []
    exp_id = exp_store.record_experience("upstream_timeout", "get_logistics", {"order_id": "ORD-1"}, {"order_id": "ORD-1"})
    assert exp_id is not None
    # same pattern reinforces instead of duplicating
    exp_id2 = exp_store.record_experience("upstream_timeout", "get_logistics", {"order_id": "ORD-1"}, {"order_id": "ORD-1"})
    assert exp_id2 == exp_id
    assert exp_store.count_experiences() == 1

    found = exp_store.find_experiences("upstream_timeout", "get_logistics")
    assert len(found) == 1
    assert found[0]["fix"] == '{"order_id": "ORD-1"}'
    # other tool not returned when filtered
    assert exp_store.find_experiences("upstream_timeout", "get_order") == []
    assert check_final_answer("", []) == []
