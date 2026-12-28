import json

from as_agent.agent.tools import FaultInjectingRegistry
from as_agent.eval.runner import compute_metrics


class _BaseRegistry:
    def names(self):
        return ["get_order"]

    def openai_tools(self):
        return [{"type": "function", "function": {"name": "get_order", "description": "", "parameters": {}}}]

    def call(self, name, arguments):
        return json.dumps({"ok": True, "tool": name}), False, 0


def _calls(seed: int, n: int = 60):
    reg = FaultInjectingRegistry(_BaseRegistry(), fault_rate=0.3, seed=seed)
    results = [reg.call("get_order", {"order_id": "ORD-1"})[0] for _ in range(n)]
    return reg, results


def test_fault_registry_seed_and_injected_counter_are_reproducible():
    reg_a, seq_a = _calls(7)
    reg_b, seq_b = _calls(7)
    reg_c, seq_c = _calls(8)
    assert reg_a.seed == 7 and reg_a.fault_rate == 0.3
    assert reg_a.injected > 0
    assert seq_a == seq_b and reg_a.injected == reg_b.injected
    assert seq_a != seq_c


def _result(tool_calls, recovered=0, tool_errors=0):
    return {
        "id": "T1", "ticket_type": "T1", "passed": True, "expected_outcome": "refund",
        "expected_amount_cents": 100, "new_aftersales": [], "one_shot": True,
        "latency_ms": 10, "usage": {"total_tokens": 10, "prompt_tokens": 5, "completion_tokens": 5},
        "llm_calls": 1, "tool_calls": tool_calls, "tool_errors": tool_errors,
        "recovered_tool_calls": recovered,
    }


def test_fault_recovery_rate_excludes_business_errors():
    recovered = {"name": "get_order", "is_error": False, "error_code": None, "recovered": True}
    business = {"name": "create_courier_ticket", "is_error": True, "error_code": "anomaly_not_found", "recovered": False}
    m = compute_metrics([_result([recovered, business], recovered=1, tool_errors=1)])
    assert m["recovered_tool_calls"] == 1
    assert m["persistent_fault_errors"] == 0
    assert m["fault_affected_calls"] == 1
    assert m["fault_recovery_rate"] == 1.0


def test_fault_recovery_rate_counts_unrecovered_injected_errors():
    recovered = {"name": "get_order", "is_error": False, "error_code": None, "recovered": True}
    exhausted = {"name": "get_order", "is_error": True, "error_code": "upstream_timeout", "recovered": False}
    m = compute_metrics([_result([recovered, exhausted], recovered=1, tool_errors=1)])
    assert m["persistent_fault_errors"] == 1
    assert m["fault_affected_calls"] == 2
    assert m["fault_recovery_rate"] == 0.5
