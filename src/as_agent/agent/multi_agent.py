"""Multi-agent orchestration: LLM Supervisor routes each ticket to a specialized worker.

- Supervisor: one short classification call -> route (refund / logistics /
  price_protection / exchange / faq / general)
- Worker: ReActAgent with a role-specific system prompt and a restricted tool set
  (context isolation: each worker only sees its own tool schemas, no supervisor or
  sibling history); all self-correction layers from AgentConfig still apply.
"""

from __future__ import annotations

import re
import time

from as_agent.agent.react_agent import RAG_SYSTEM_PROMPT, AgentConfig, ReActAgent
from as_agent.agent.tools import FilteredRegistry

PROMPT_VERSION = "multi-v2"

SUPERVISOR_PROMPT = """你是售后工单分诊 Supervisor。根据用户与客服的完整对话，判断工单应交给哪类专家处理。
只输出 JSON：{"route": "...", "reason": "..."}
可选 route：
- refund：退货退款、七天无理由、质量问题退货（含无凭证/超时）、运费承担、重复申请、部分退款、大额退款
- logistics：未发货催发、揽收超时、在途停滞、丢件、派送失败、物流显示已签收但未收到
- price_protection：价保、降价补差价、价保周期、已价保再次申请
- exchange：换货、补发、少件、破损、错发
- faq：纯政策/商品规则咨询、商品属性问答（不涉及具体订单的写操作），以及发票、超范围请求等
- general：其他或无法判断
只输出 JSON，不要输出解释或多余文字。"""

ROLES: dict[str, str] = {
    "refund": "【角色：退款专员】你专注处理退货退款、质量问题凭证、运费判定与退款执行；不处理价保与物流异常核查。",
    "logistics": "【角色：物流异常专员】你专注处理未发货、揽收超时、在途停滞、丢件、派送失败、已签收未收到；先查物流异常再给方案。",
    "price_protection": "【角色：价保专员】你专注处理价保资格、价保周期、差价计算与已价保补差。",
    "exchange": "【角色：换货补发专员】你专注处理换货、补发、少件、破损、错发。",
    "faq": "【角色：政策咨询专员】你只通过知识库检索回答政策与商品规则问题，不做写操作；如用户需要办理业务，说明并引导或按规则转人工。",
    "general": "【角色：综合售后专员】你负责综合售后问题。",
}

ROUTE_TOOLS: dict[str, set[str]] = {
    "refund": {
        "get_order", "get_product", "get_logistics", "list_user_orders", "calc_refund_quote",
        "search_policy", "get_policy_doc", "create_refund", "create_return", "escalate_ticket",
    },
    "logistics": {
        "get_order", "get_logistics", "get_product", "calc_refund_quote", "search_policy", "get_policy_doc",
        "create_refund", "create_reship", "create_courier_ticket", "escalate_ticket", "list_user_orders",
    },
    "price_protection": {
        "get_order", "get_product", "calc_price_protection_quote", "search_policy", "get_policy_doc",
        "create_price_protection", "escalate_ticket", "list_user_orders",
    },
    "exchange": {
        "get_order", "get_product", "get_logistics", "calc_refund_quote", "search_policy", "get_policy_doc",
        "create_exchange", "create_reship", "create_courier_ticket", "create_refund", "escalate_ticket",
        "list_user_orders",
    },
    "faq": {"search_policy", "get_policy_doc", "get_order", "get_product", "escalate_ticket"},
}


def _parse_route(text: str) -> str:
    match = re.search(r'"route"\s*:\s*"([a-z_]+)"', text or "")
    route = match.group(1) if match else "general"
    return route if route in ROLES else "general"


class MultiAgentOrchestrator:
    prompt_version = PROMPT_VERSION

    def __init__(self, llm, registry, *, config: AgentConfig | None = None):
        self.llm = llm
        self.registry = registry
        self.config = config or AgentConfig(use_verifier=True, use_fault_retry=True)

    def classify(self, case: dict):
        parts = [
            f"{'用户' if h.get('role') == 'user' else '客服'}：{h.get('content', '')}"
            for h in (case.get("history") or [])
            if h.get("role") in ("user", "assistant") and h.get("content")
        ]
        parts += [f"用户：{t}" for t in case["turns"]]
        transcript = "\n".join(parts)
        messages = [
            {"role": "system", "content": SUPERVISOR_PROMPT},
            {"role": "user", "content": transcript},
        ]
        small_chat = getattr(self.llm, "small_chat", None)
        if callable(small_chat):
            response = small_chat(messages, max_tokens=120)  # cheap router model (fallback: main model)
        else:
            response = self.llm.chat(messages, tools=None, max_tokens=120)
        return _parse_route(response.content), response

    def run_case(self, case: dict, tracer=None) -> dict:
        started = time.perf_counter()
        try:
            route, sup_resp = self.classify(case)
        except Exception:
            route, sup_resp = "general", None
        if tracer and sup_resp is not None:
            tracer.add_llm_step(0, sup_resp, -1)  # turn -1 = supervisor classification

        allowed = ROUTE_TOOLS.get(route)
        worker = ReActAgent(
            self.llm,
            FilteredRegistry(self.registry, allowed),
            config=self.config,
            system_prompt=ROLES[route] + "\n\n" + RAG_SYSTEM_PROMPT,
            prompt_version=f"multi-{route}",
        )
        run = worker.run_case(case, tracer=tracer)

        if sup_resp is not None:
            run["usage"]["prompt_tokens"] += sup_resp.usage.prompt_tokens
            run["usage"]["completion_tokens"] += sup_resp.usage.completion_tokens
            run["usage"]["total_tokens"] += sup_resp.usage.total_tokens
            run["llm_calls"] += 1
            run["steps"] += 1
        run["latency_ms"] = int((time.perf_counter() - started) * 1000)
        run["prompt_version"] = PROMPT_VERSION
        run["route"] = route
        run["allowed_tools"] = sorted(allowed) if allowed else "all"
        return run
