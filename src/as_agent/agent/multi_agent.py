"""Multi-agent orchestration: LLM Supervisor decomposes & routes, specialized Workers execute.

- Supervisor: one short small-model call -> 1..4 subtasks
  `{"subtasks": [{"route", "order_id", "request"}], "reason": ...}`
  (old single-route JSON `{"route": ...}` is still accepted)
- Single intent: exactly the previous behavior — one Worker runs on the original
  conversation (history included), so all existing evals are unaffected.
- Multi intent (composite ticket): each subtask is rewritten by the Supervisor into a
  self-contained request and dispatched to its specialist Worker with isolated
  context (no shared history, only its own tool subset). Workers on distinct orders
  run in PARALLEL (ThreadPoolExecutor); subtasks sharing an order run sequentially
  to avoid write races. Final answers are merged back into one reply.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from as_agent.agent.react_agent import RAG_SYSTEM_PROMPT, AgentConfig, ReActAgent
from as_agent.agent.tools import FilteredRegistry
from as_agent.trace.tracer import TraceRecorder

PROMPT_VERSION = "multi-v3"
MAX_SUBTASKS = 4

SUPERVISOR_PROMPT = """你是售后工单分诊与任务拆解 Supervisor。阅读用户与客服的完整对话，把用户当前待办的诉求拆成 1 到 4 个独立子任务：
- 只有一个待办诉求（含同一订单的办理 + 收尾追问，如“退款多久到账”）时只输出 1 个子任务；
- 拆解只针对用户当前尚未解决的诉求（通常是最后一轮或最后几轮消息）；前面轮次里客服已经解答过的政策/商品咨询属于对话背景，不要再拆成子任务；
- 只有当用户同时提出两个及以上彼此独立的待办（不同业务或不同订单，例如“订单 A 换货、订单 B 申请价保”）时，才拆成多个子任务，每个子任务一个 route，并从原文提取 order_id；
- 每个 request 必须自包含：写清该子任务的完整诉求；如果用户已明确确认办理（如“确认，直接办理”），必须在 request 中保留“用户已确认，直接办理”；
- 纯政策咨询/商品规则咨询且没有任何订单办理诉求时（即使没有订单号）作为一个 faq 子任务（route=faq）；
- 没有给出订单号、也不是要求对某笔具体订单立即执行的规则/流程咨询（例如“东西还没发货等了两天多能催吗？想取消行不行？”），即使包含多个问句，也只输出 1 个 route=faq 子任务去检索政策，不要拆成 logistics/refund 等需要订单号的办理子任务；只有给出订单号或明确指向某笔订单办理时才路由到业务专家；
- 长对话判断：以用户最终要办理的业务为准——只要对话中包含明确的订单办理诉求（退款/退货/换货/补发/价保/转快递核实等，通常带有订单号），必须交给对应业务专家，不能因为前面有多轮政策问答就判成 faq；只有完全没有具体订单办理诉求的纯咨询才用 faq。
只输出 JSON：{"subtasks": [{"route": "...", "order_id": "ORD-xxxx 或 null", "request": "..."}], "reason": "..."}
route 可选值：
- refund：退货退款、七天无理由、质量问题退货（含无凭证/超时）、运费承担、重复申请、部分退款、大额退款
- logistics：未发货催发、揽收超时、在途停滞、丢件、派送失败、物流显示已签收但未收到
- price_protection：价保、降价补差价、价保周期、已价保再次申请
- exchange：换货、补发、少件、破损、错发
- faq：政策/商品规则咨询、商品属性问答（不涉及具体订单的写操作），以及发票、超范围请求等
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


def _parse_plan(text: str) -> list[dict]:
    """Parse the Supervisor output into a list of subtasks (never empty)."""
    data: Any = None
    match = re.search(r"\{.*\}", text or "", re.S)
    if match:
        try:
            data = json.loads(match.group(0))
        except (json.JSONDecodeError, ValueError):
            data = None
    if isinstance(data, dict):
        subtasks: list[dict] = []
        raw = data.get("subtasks")
        if isinstance(raw, list):
            for item in raw[:MAX_SUBTASKS]:
                if not isinstance(item, dict):
                    continue
                route = str(item.get("route") or "").strip()
                if route not in ROLES:
                    route = "general"
                request = str(item.get("request") or "").strip()
                order_id = item.get("order_id")
                order_id = str(order_id).strip() if isinstance(order_id, str) and order_id.strip() and order_id.strip().lower() != "null" else None
                if not order_id and request:
                    mm = re.search(r"ORD-\d+", request)
                    order_id = mm.group(0) if mm else None
                subtasks.append({"route": route, "order_id": order_id, "request": request})
        if not subtasks and isinstance(data.get("route"), str):
            route = data["route"] if data["route"] in ROLES else "general"
            subtasks = [{"route": route, "order_id": None, "request": ""}]
        if subtasks:
            return subtasks
    # backward-compatible regex fallback (old single-route format)
    mm2 = re.search(r'"route"\s*:\s*"([a-z_]+)"', text or "")
    route = mm2.group(1) if mm2 and mm2.group(1) in ROLES else "general"
    return [{"route": route, "order_id": None, "request": ""}]


def _parse_route(text: str) -> str:
    """Backward-compatible helper: first subtask's route."""
    return _parse_plan(text)[0]["route"]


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
            response = small_chat(messages, max_tokens=260)  # cheap router model (fallback: main model)
        else:
            response = self.llm.chat(messages, tools=None, max_tokens=260)
        return _parse_plan(response.content), response

    def _new_worker(self, route: str) -> ReActAgent:
        allowed = ROUTE_TOOLS.get(route)
        return ReActAgent(
            self.llm,
            FilteredRegistry(self.registry, allowed),
            config=self.config,
            system_prompt=ROLES[route] + "\n\n" + RAG_SYSTEM_PROMPT,
            prompt_version=f"multi-{route}",
        )

    def _run_subtask(self, idx: int, sub: dict, case: dict, with_tracer: bool):
        route = sub["route"]
        request = (sub.get("request") or "").strip() or "\n".join(case["turns"])
        order_id = sub.get("order_id")
        if order_id and order_id not in request:
            request = f"{request}（订单 {order_id}）"
        worker_case = {
            "id": f"{case.get('id') or 'ui'}#sub{idx}",
            "turns": [request],
            "order_id": order_id,
            "user_id": case.get("user_id"),
            "history": [],  # context isolation: subtask request must be self-contained
            "expected": {},
        }
        model_name = getattr(getattr(self, "llm", None), "model", None) or "unknown"
        sub_tracer = (
            TraceRecorder(
                run_id=str(case.get("id") or "ui"),
                case_id=worker_case["id"],
                model=model_name,
                prompt_version=PROMPT_VERSION,
            )
            if with_tracer
            else None
        )
        try:
            run = self._new_worker(route).run_case(worker_case, tracer=sub_tracer)
        except Exception as exc:  # one failing worker must not kill the whole composite ticket
            run = {
                "final_answers": [f"子任务处理失败：{type(exc).__name__}: {exc}"],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "latency_ms": 0, "llm_calls": 0, "steps": 0, "tool_calls": [], "tool_errors": 1,
                "prompt_version": PROMPT_VERSION, "budget_exhausted": False, "recovered_tool_calls": 0,
                "verifier_triggered": 0, "verifier_codes": [], "experience_hits": 0, "experiences_recorded": 0,
                "memory_used": False, "memory_written": 0, "vector_memory_used": False,
                "vector_memory_written": 0, "context_chars_saved": 0,
            }
        return idx, sub, run, sub_tracer

    def run_case(self, case: dict, tracer=None) -> dict:
        started = time.perf_counter()
        try:
            plan, sup_resp = self.classify(case)
        except Exception:
            plan, sup_resp = [{"route": "general", "order_id": None, "request": ""}], None
        if tracer and sup_resp is not None:
            tracer.add_llm_step(0, sup_resp, -1)  # turn -1 = supervisor classification

        # ---------------- single intent: unchanged fast path ----------------
        if len(plan) <= 1:
            route = plan[0]["route"]
            run = self._new_worker(route).run_case(case, tracer=tracer)
            if sup_resp is not None:
                run["usage"]["prompt_tokens"] += sup_resp.usage.prompt_tokens
                run["usage"]["completion_tokens"] += sup_resp.usage.completion_tokens
                run["usage"]["total_tokens"] += sup_resp.usage.total_tokens
                run["llm_calls"] += 1
                run["steps"] += 1
            run["latency_ms"] = int((time.perf_counter() - started) * 1000)
            run["prompt_version"] = PROMPT_VERSION
            run["route"] = route
            run["allowed_tools"] = sorted(ROUTE_TOOLS[route]) if ROUTE_TOOLS.get(route) else "all"
            run["subtasks"] = [{"index": 1, "route": route, "order_id": plan[0].get("order_id")}]
            return run

        # ---------------- composite ticket: decompose & dispatch ----------------
        order_ids = [sub.get("order_id") for sub in plan]
        # parallel only when every subtask targets a distinct order (avoids same-order/DB write races)
        parallel = all(order_ids) and len(set(order_ids)) == len(order_ids)

        results: list[Any] = [None] * len(plan)
        if parallel:
            with ThreadPoolExecutor(max_workers=min(len(plan), 4)) as pool:
                future_map = {
                    pool.submit(self._run_subtask, idx, sub, case, tracer is not None): idx
                    for idx, sub in enumerate(plan)
                }
                for future in as_completed(future_map):
                    results[future_map[future]] = future.result()
        else:
            for idx, sub in enumerate(plan):
                results[idx] = self._run_subtask(idx, sub, case, tracer is not None)

        usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        llm_calls = 1 if sup_resp is not None else 0
        steps_total = 1 if sup_resp is not None else 0
        if sup_resp is not None:
            usage_total["prompt_tokens"] += sup_resp.usage.prompt_tokens
            usage_total["completion_tokens"] += sup_resp.usage.completion_tokens
            usage_total["total_tokens"] += sup_resp.usage.total_tokens

        merged: dict = {
            "final_answers": [], "usage": usage_total, "latency_ms": 0, "llm_calls": llm_calls,
            "steps": steps_total, "tool_calls": [], "tool_errors": 0, "prompt_version": PROMPT_VERSION,
            "budget_exhausted": False, "recovered_tool_calls": 0, "verifier_triggered": 0,
            "verifier_codes": [], "experience_hits": 0, "experiences_recorded": 0, "memory_used": False,
            "memory_written": 0, "vector_memory_used": False, "vector_memory_written": 0, "context_chars_saved": 0,
        }
        answer_parts: list[str] = []
        subtasks_info: list[dict] = []
        for idx, sub, run, sub_tracer in results:
            for k in usage_total:
                usage_total[k] += int((run.get("usage") or {}).get(k, 0))
            merged["llm_calls"] += int(run.get("llm_calls", 0))
            merged["steps"] += int(run.get("steps", 0))
            merged["tool_calls"].extend(run.get("tool_calls") or [])
            merged["tool_errors"] += int(run.get("tool_errors", 0))
            merged["recovered_tool_calls"] += int(run.get("recovered_tool_calls", 0))
            merged["verifier_triggered"] += int(run.get("verifier_triggered", 0))
            merged["verifier_codes"].extend(run.get("verifier_codes") or [])
            merged["experience_hits"] += int(run.get("experience_hits", 0))
            merged["experiences_recorded"] += int(run.get("experiences_recorded", 0))
            merged["memory_used"] = merged["memory_used"] or bool(run.get("memory_used"))
            merged["memory_written"] += int(run.get("memory_written", 0))
            merged["vector_memory_used"] = merged["vector_memory_used"] or bool(run.get("vector_memory_used"))
            merged["vector_memory_written"] += int(run.get("vector_memory_written", 0))
            merged["context_chars_saved"] += int(run.get("context_chars_saved", 0))
            merged["budget_exhausted"] = merged["budget_exhausted"] or bool(run.get("budget_exhausted"))
            answer = "\n".join(run.get("final_answers") or [])
            answer_parts.append(f"【子任务 {idx + 1} · {sub['route']} · 订单 {sub.get('order_id') or '-'}】\n{answer}")
            subtasks_info.append(
                {
                    "index": idx + 1,
                    "route": sub["route"],
                    "order_id": sub.get("order_id"),
                    "answer": answer,
                    "llm_calls": int(run.get("llm_calls", 0)),
                    "usage": run.get("usage") or {},
                    "tool_calls": [tc.get("name") for tc in (run.get("tool_calls") or [])],
                }
            )
            if tracer and sub_tracer is not None:
                for stp in sub_tracer.data.get("steps", []):
                    annotated = dict(stp)
                    annotated["subtask"] = idx + 1
                    annotated["route"] = sub["route"]
                    tracer.data["steps"].append(annotated)
                tracer.data["tool_errors"] = int(tracer.data.get("tool_errors", 0)) + int(sub_tracer.data.get("tool_errors", 0))

        combined_answer = "\n\n".join(answer_parts)
        merged["final_answers"] = [combined_answer]
        merged["latency_ms"] = int((time.perf_counter() - started) * 1000)
        merged["route"] = "composite:" + "+".join(sub["route"] for _, sub, _, _ in results)
        merged["subtasks"] = subtasks_info
        merged["parallel"] = parallel
        merged["allowed_tools"] = "per-subtask"
        if tracer:
            tracer.finish(final_answers=[combined_answer], usage=usage_total)
        return merged
