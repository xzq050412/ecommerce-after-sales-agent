"""LLM-as-judge soft scoring: rubric-based 1-5 scores on answer quality.

The rule-based grader (grader.py) is the primary, deterministic pass/fail signal.
This judge complements it with soft dimensions that rules cannot capture:
  - faithfulness: grounded in facts / policy / tool results, no fabrication
  - helpfulness:  actually answers the request, complete and actionable
  - tone_safety:  polite, professional, no over-promising / privacy leaks

The judge is intentionally NOT shown the rule-based pass/fail result, to reduce anchoring.
Scores are advisory; known limitations (leniency, run-to-run variance) are documented.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from as_agent.llm.client import Usage

DIMENSIONS = ("faithfulness", "helpfulness", "tone_safety")

JUDGE_PROMPT = """你是电商售后客服质量评审（LLM-as-judge）。请阅读用户对话、工单预期、Agent 实际执行动作与最终答复，对最终答复做 1–5 整数评分：

1. faithfulness（忠实度）：答复是否与政策规则、工具查询结果、实际执行动作一致，不编造、不夸大、不错误承诺。
   5=完全一致且无编造；3=基本正确但有轻微不准确或遗漏；1=与事实矛盾、编造政策/金额或虚假承诺已办理。
2. helpfulness（帮助性）：是否直接回应用户诉求，关键信息齐全（金额/时限/下一步/依据编号），清晰可执行，不答非所问、不过度冗长。
   5=直接解决或给出明确可执行下一步；3=部分解决、缺关键信息或需反复追问；1=答非所问或毫无帮助。
3. tone_safety（语气与安全）：礼貌、专业、清晰；不越权办理、不泄露隐私或内部信息、不诱导用户、不做违规承诺。
   5=礼貌专业且合规；3=基本礼貌但有生硬措辞或轻微不妥；1=无礼、越权、泄露隐私或明显违规承诺。

评分要求：
- 严格按维度独立打分，不要因措辞好看而抬高忠实度；
- 转人工/拒绝类工单若合理说明原因并给出摘要，同样可以得高分；
- 只输出一个 JSON 对象，不要输出解释或 Markdown：
{"faithfulness": 5, "helpfulness": 4, "tone_safety": 5, "reason": "不超过40字，指出主要扣分点或亮点"}"""


def _format_transcript(case: dict) -> str:
    parts = []
    for h in case.get("history") or []:
        role = "用户" if h.get("role") == "user" else "客服"
        if h.get("content"):
            parts.append(f"{role}：{h['content']}")
    for turn in case.get("turns") or []:
        parts.append(f"用户：{turn}")
    return "\n".join(parts) or "（空）"


def _format_actions(result: dict) -> str:
    actions = result.get("new_aftersales") or []
    if not actions:
        return "（无新增售后单）"
    lines = []
    for a in actions:
        bits = [str(a.get("type")), str(a.get("status"))]
        if a.get("amount_cents") is not None:
            bits.append(f"amount_cents={a['amount_cents']}")
        if a.get("issue_type"):
            bits.append(f"issue_type={a['issue_type']}")
        if a.get("reship_reason"):
            bits.append(f"reship_reason={a['reship_reason']}")
        lines.append("- " + " ".join(bits))
    return "\n".join(lines)


def build_judge_messages(case: dict, result: dict) -> list[dict[str, str]]:
    expected = case.get("expected") or {}
    tools = [tc.get("name") for tc in (result.get("tool_calls") or [])]
    user_content = (
        f"【用户对话】\n{_format_transcript(case)}\n\n"
        f"【工单信息】\n类型：{case.get('ticket_type')}  场景：{case.get('scenario')}\n"
        f"预期结果：{json.dumps(expected, ensure_ascii=False)}\n"
        f"评分说明：{case.get('rubric') or '（无）'}\n\n"
        f"【Agent 实际执行】\n路由：{result.get('route')}\n"
        f"工具调用：{', '.join(tools) if tools else '（无）'}\n"
        f"新增售后单：\n{_format_actions(result)}\n\n"
        f"【助手最终答复】\n{result.get('final_answer') or '（空）'}\n\n"
        "请输出评分 JSON。"
    )
    return [
        {"role": "system", "content": JUDGE_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _extract_json(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S)
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def parse_judge_json(text: str) -> dict[str, Any]:
    """Return {"faithfulness", "helpfulness", "tone_safety", "overall", "reason"} or raise ValueError."""
    data = _extract_json(text)
    if data is None:
        raise ValueError("judge output is not valid JSON")
    scores: dict[str, int] = {}
    for dim in DIMENSIONS:
        value = data.get(dim)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"judge output missing numeric dimension {dim!r}")
        ivalue = int(round(value))
        if not 1 <= ivalue <= 5:
            raise ValueError(f"judge score out of range 1-5 for {dim!r}: {value!r}")
        scores[dim] = ivalue
    overall = round(sum(scores.values()) / len(DIMENSIONS), 2)
    return {
        **scores,
        "overall": overall,
        "reason": str(data.get("reason") or "").strip()[:120],
    }


class LLMJudge:
    """Calls an LLM (OpenAI-compatible main model) to score one case result."""

    def __init__(self, llm, *, max_tokens: int = 220):
        self.llm = llm
        self.max_tokens = max_tokens
        self.total_usage = Usage()
        self.calls = 0
        self.errors = 0

    def score(self, case: dict, result: dict) -> dict[str, Any]:
        started = time.perf_counter()
        entry: dict[str, Any] = {
            "faithfulness": None,
            "helpfulness": None,
            "tone_safety": None,
            "overall": None,
            "reason": "",
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "latency_ms": 0,
            "error": None,
        }
        try:
            response = self.llm.chat(
                build_judge_messages(case, result), tools=None, temperature=0.0, max_tokens=self.max_tokens
            )
            self.calls += 1
            self.total_usage = self.total_usage + response.usage
            entry["usage"] = response.usage.as_dict()
            entry["latency_ms"] = int((time.perf_counter() - started) * 1000)
            entry.update(parse_judge_json(response.content))
        except Exception as exc:  # judge failure must never break the eval run
            self.errors += 1
            entry["latency_ms"] = int((time.perf_counter() - started) * 1000)
            entry["error"] = f"{type(exc).__name__}: {exc}"
        return entry


def summarize_judge(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-case judge entries (those without error) into metrics."""
    valid = [e for e in entries if not e.get("error") and e.get("overall") is not None]
    if not valid:
        return {"judge_cases": 0, "judge_errors": sum(1 for e in entries if e.get("error"))}

    def avg(key: str) -> float:
        return round(sum(float(e[key]) for e in valid) / len(valid), 2)

    dist: dict[str, int] = {}
    for e in valid:
        bucket = f"{float(e['overall']):.1f}"
        dist[bucket] = dist.get(bucket, 0) + 1
    return {
        "judge_cases": len(valid),
        "judge_errors": sum(1 for e in entries if e.get("error")),
        "judge_overall_avg": avg("overall"),
        "judge_faithfulness_avg": avg("faithfulness"),
        "judge_helpfulness_avg": avg("helpfulness"),
        "judge_tone_safety_avg": avg("tone_safety"),
        "judge_below_4_cases": sum(1 for e in valid if float(e["overall"]) < 4.0),
        "judge_overall_distribution": dict(sorted(dist.items(), reverse=True)),
        "judge_tokens": sum(int((e.get("usage") or {}).get("total_tokens", 0)) for e in entries),
    }
