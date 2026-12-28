"""Evaluation runner: loads golden cases, runs an agent on a copied DB, grades, aggregates."""

from __future__ import annotations

import json
import statistics
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from as_agent.db import base as db_base
from as_agent.db.models import Aftersale, Order
from as_agent.eval.grader import grade_case
from as_agent.eval.judge import summarize_judge
from as_agent.trace.tracer import TraceRecorder, TraceWriter


def load_cases(paths: list[Path]) -> list[dict]:
    cases: list[dict] = []
    for path in paths:
        with Path(path).open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    cases.append(json.loads(line))
    return cases


def _percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = (len(values) - 1) * pct
    f = int(k)
    c = min(f + 1, len(values) - 1)
    return float(values[f] + (values[c] - values[f]) * (k - f))


def run_eval(
    *,
    cases: list[dict],
    agent,
    model_name: str,
    output_dir: Path,
    trace_path: Path | None = None,
    run_id: str | None = None,
    limit: int | None = None,
    judge=None,
) -> dict:
    """Run all cases sequentially against the currently configured DB engine."""
    run_id = run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if limit:
        cases = cases[:limit]

    tracer_writer = TraceWriter(trace_path or (output_dir / f"traces_{run_id}.jsonl"), run_id=run_id)
    results: list[dict] = []
    t_start = time.perf_counter()

    for case in cases:
        case_id = case["id"]
        order_id = case.get("order_id")
        with db_base.session_scope() as session:
            before_id = session.scalar(select(Aftersale.id).order_by(Aftersale.id.desc()).limit(1)) or 0

        tracer = TraceRecorder(
            run_id=run_id, case_id=case_id, model=model_name, prompt_version=getattr(agent, "prompt_version", "unknown")
        )
        error: str | None = None
        try:
            run = agent.run_case(case, tracer=tracer)
        except Exception as exc:  # keep the run going; record as failed case
            error = f"{type(exc).__name__}: {exc}"
            run = {
                "final_answers": [],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "latency_ms": 0,
                "llm_calls": 0,
                "steps": 0,
                "tool_calls": [],
                "tool_errors": 0,
            }
            tracer.finish(final_answers=[], usage=run["usage"], error=error)

        with db_base.session_scope() as session:
            stmt = select(Aftersale).where(Aftersale.id > before_id).order_by(Aftersale.id)
            new_rows = list(session.scalars(stmt).all())
            if order_id:
                new_rows = [a for a in new_rows if a.order_id == order_id]
            order_after = session.get(Order, order_id) if order_id else None
            grade = grade_case(case, new_aftersales=new_rows, final_answers=run["final_answers"], order_after=order_after)
            new_summary = [
                {
                    "id": a.id,
                    "type": a.type,
                    "status": a.status,
                    "amount_cents": a.amount_cents,
                    "payload_keys": sorted((a.payload or {}).keys()),
                    "issue_type": (a.payload or {}).get("issue_type"),
                    "reship_reason": (a.payload or {}).get("reship_reason"),
                }
                for a in new_rows
            ]
            aftersale_rows = new_summary

        # one-shot: solved in a single session without handoff to a human
        one_shot = grade["passed"] and not any(a["type"] == "escalation" for a in aftersale_rows)
        result = {
            "id": case_id,
            "split": case.get("split"),
            "ticket_type": case["ticket_type"],
            "scenario": case["scenario"],
            "order_id": order_id,
            "expected_outcome": case["expected"]["outcome"],
            "expected_amount_cents": case["expected"].get("amount_cents"),
            "expected_cite_any": case["expected"].get("cite_any"),
            "passed": grade["passed"],
            "reasons": grade["reasons"],
            "outcome_actual": grade["outcome_actual"],
            "one_shot": one_shot,
            "new_aftersales": aftersale_rows,
            "usage": run["usage"],
            "latency_ms": run["latency_ms"],
            "llm_calls": run["llm_calls"],
            "steps": run["steps"],
            "tool_calls": run["tool_calls"],
            "tool_errors": run["tool_errors"],
            "recovered_tool_calls": run.get("recovered_tool_calls", 0),
            "verifier_triggered": run.get("verifier_triggered", 0),
            "verifier_codes": run.get("verifier_codes", []),
            "experience_hits": run.get("experience_hits", 0),
            "experiences_recorded": run.get("experiences_recorded", 0),
            "memory_used": run.get("memory_used", False),
            "memory_written": run.get("memory_written", 0),
            "vector_memory_used": run.get("vector_memory_used", False),
            "vector_memory_written": run.get("vector_memory_written", 0),
            "context_chars_saved": run.get("context_chars_saved", 0),
            "route": run.get("route"),
            "subtasks": run.get("subtasks"),
            "parallel": run.get("parallel"),
            "final_answer": "\n---\n".join(run["final_answers"]),
            "error": error,
        }
        if judge is not None and not error:
            result["judge"] = judge.score(case, result)
        results.append(result)
        tracer.data["result"] = {"passed": grade["passed"], "reasons": grade["reasons"]}
        tracer_writer.write(tracer.data)
        status = "PASS" if grade["passed"] else "FAIL"
        print(f"[{status}] {case_id} {case['ticket_type']:3s} {case['scenario']:24s} steps={run['steps']:2d} tok={run['usage']['total_tokens']:5d} {('| ' + '; '.join(grade['reasons'])) if grade['reasons'] else ''}", flush=True)

    metrics = compute_metrics(results)
    registry = getattr(agent, "registry", None)
    if registry is not None and hasattr(registry, "injected"):
        metrics["fault_rate"] = getattr(registry, "fault_rate", None)
        metrics["fault_seed"] = getattr(registry, "seed", None)
        metrics["fault_injected"] = int(getattr(registry, "injected", 0))
    metrics.update(
        {
            "run_id": run_id,
            "model": model_name,
            "prompt_version": getattr(agent, "prompt_version", "unknown"),
            "cases": len(results),
            "duration_ms": int((time.perf_counter() - t_start) * 1000),
            "trace_path": str(tracer_writer.path),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }
    )

    with (output_dir / "metrics.json").open("w", encoding="utf-8") as fh:
        json.dump(metrics, fh, ensure_ascii=False, indent=2)
    with (output_dir / "results.jsonl").open("w", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    (output_dir / "report.md").write_text(render_report(metrics, results), encoding="utf-8")
    return {"metrics": metrics, "results": results, "output_dir": str(output_dir)}


def compute_metrics(results: list[dict]) -> dict:
    n = len(results)
    if n == 0:
        return {}
    passed = [r for r in results if r["passed"]]
    non_escalate = [r for r in results if r["expected_outcome"] != "escalate"]
    amount_cases = [r for r in results if r.get("expected_amount_cents") is not None]

    def amount_correct(r: dict) -> bool:
        exp_type = {"refund": "refund", "price_protection": "price_protection"}.get(r["expected_outcome"])
        return any(
            a["type"] == exp_type and a["amount_cents"] == r["expected_amount_cents"] for a in r["new_aftersales"]
        )

    latencies = [r["latency_ms"] for r in results]
    tokens = [r["usage"]["total_tokens"] for r in results]
    by_type: dict[str, dict] = {}
    for r in results:
        bucket = by_type.setdefault(r["ticket_type"], {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(r["passed"])
    cite_cases = [r for r in results if r.get("expected_cite_any")]
    recovered = sum(r.get("recovered_tool_calls", 0) for r in results)
    fault_codes = {"upstream_timeout", "service_unavailable"}
    persistent_fault_errors = sum(
        1
        for r in results
        for t in r.get("tool_calls", [])
        if not t.get("recovered") and t.get("error_code") in fault_codes
    )
    fault_denominator = recovered + persistent_fault_errors

    def cites_correctly(r: dict) -> bool:
        upper = (r.get("final_answer") or "").upper()
        return any(cid.upper() in upper for cid in r["expected_cite_any"])

    return {
        "task_success_rate": round(len(passed) / n, 4),
        "passed": len(passed),
        "total": n,
        "one_shot_resolution_rate": round(
            sum(1 for r in non_escalate if r["one_shot"]) / len(non_escalate), 4
        )
        if non_escalate
        else 0.0,
        "key_action_amount_accuracy": round(sum(1 for r in amount_cases if amount_correct(r)) / len(amount_cases), 4)
        if amount_cases
        else None,
        "amount_cases": len(amount_cases),
        "citation_accuracy": round(sum(1 for r in cite_cases if cites_correctly(r)) / len(cite_cases), 4)
        if cite_cases
        else None,
        "citation_cases": len(cite_cases),
        "recovered_tool_calls": recovered,
        "persistent_fault_errors": persistent_fault_errors,
        "fault_affected_calls": fault_denominator,
        "fault_recovery_rate": round(recovered / fault_denominator, 4) if fault_denominator else None,
        "verifier_triggers": sum(r.get("verifier_triggered", 0) for r in results),
        "experience_hits": sum(r.get("experience_hits", 0) for r in results),
        "experiences_recorded": sum(r.get("experiences_recorded", 0) for r in results),
        "context_chars_saved": sum(r.get("context_chars_saved", 0) for r in results),
        "memory_writes": sum(r.get("memory_written", 0) for r in results),
        "vector_memory_writes": sum(r.get("vector_memory_written", 0) for r in results),
        "vector_memory_recall_cases": sum(1 for r in results if r.get("vector_memory_used")),
        "handoff_rate": round(sum(1 for r in results if any(a["type"] == "escalation" for a in r["new_aftersales"])) / n, 4),
        "avg_tokens_per_case": round(statistics.mean(tokens), 1),
        "avg_prompt_tokens": round(statistics.mean([r["usage"]["prompt_tokens"] for r in results]), 1),
        "avg_completion_tokens": round(statistics.mean([r["usage"]["completion_tokens"] for r in results]), 1),
        "avg_llm_calls": round(statistics.mean([r["llm_calls"] for r in results]), 2),
        "avg_latency_ms": round(statistics.mean(latencies), 1),
        "p50_latency_ms": round(_percentile(latencies, 0.50), 1),
        "p95_latency_ms": round(_percentile(latencies, 0.95), 1),
        "total_tool_calls": sum(len(r["tool_calls"]) for r in results),
        "tool_errors": sum(r["tool_errors"] for r in results),
        "runtime_errors": sum(1 for r in results if r.get("error")),
        "by_ticket_type": by_type,
        "composite_cases": sum(1 for r in results if str(r.get("route") or "").startswith("composite")),
        "parallel_cases": sum(1 for r in results if r.get("parallel")),
        **summarize_judge([r["judge"] for r in results if r.get("judge")]),
    }


def render_report(metrics: dict, results: list[dict]) -> str:
    lines = [
        f"# Eval Report — {metrics.get('run_id')}",
        "",
        f"- model: `{metrics.get('model')}`  prompt: `{metrics.get('prompt_version')}`  cases: {metrics.get('cases')}",
        f"- duration: {metrics.get('duration_ms', 0) / 1000:.1f}s  trace: `{metrics.get('trace_path')}`",
        "",
        "## Metrics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| 端到端任务成功率 | {metrics['task_success_rate']:.2%} ({metrics['passed']}/{metrics['total']}) |",
        f"| 一次解决率（非转人工用例） | {metrics['one_shot_resolution_rate']:.2%} |",
        f"| 关键动作金额准确率 | {metrics['key_action_amount_accuracy']:.2%} ({metrics['amount_cases']} 条含金额用例) |"
        if metrics.get("key_action_amount_accuracy") is not None
        else "| 关键动作金额准确率 | n/a |",
        f"| 转人工率 | {metrics['handoff_rate']:.2%} |"
        + (
            f"\n| 引用正确率 | {metrics['citation_accuracy']:.2%} ({metrics['citation_cases']} 条引用用例) |"
            if metrics.get("citation_accuracy") is not None
            else ""
        ),
        f"| 平均 token / 用例 | {metrics['avg_tokens_per_case']} (prompt {metrics['avg_prompt_tokens']} / completion {metrics['avg_completion_tokens']}) |",
        f"| 平均 LLM 调用次数 | {metrics['avg_llm_calls']} |",
        f"| 延迟 P50 / P95 | {metrics['p50_latency_ms']} ms / {metrics['p95_latency_ms']} ms |",
        f"| 工具调用总数 / 工具异常 | {metrics['total_tool_calls']} / {metrics['tool_errors']} |",
    ]
    if metrics.get("fault_rate"):
        lines += [
            "",
            "## 故障注入",
            "",
            f"- fault_rate={metrics.get('fault_rate')} seed={metrics.get('fault_seed')} "
            f"injected={metrics.get('fault_injected', 0)} affected_calls={metrics.get('fault_affected_calls', 0)}",
            f"- recovered_calls={metrics.get('recovered_tool_calls', 0)} "
            f"persistent_fault_errors={metrics.get('persistent_fault_errors', 0)} "
            f"fault_recovery_rate={metrics.get('fault_recovery_rate')}",
        ]
    lines += [
        "",
        "## By ticket type",
        "",
        "| Type | Passed | Total | Rate |",
        "|---|---|---|---|",
    ]
    for t, b in sorted(metrics["by_ticket_type"].items()):
        lines.append(f"| {t} | {b['passed']} | {b['total']} | {b['passed'] / b['total']:.0%} |")

    if metrics.get("judge_cases"):
        lines += [
            "",
            "## LLM-as-judge（软评分，1–5，仅供参考）",
            "",
            f"有效评分 {metrics['judge_cases']} 条（失败 {metrics.get('judge_errors', 0)} 条）；"
            f"overall 均值 **{metrics['judge_overall_avg']}**，"
            f"分布 {metrics.get('judge_overall_distribution')}；"
            f"faithfulness {metrics['judge_faithfulness_avg']} / "
            f"helpfulness {metrics['judge_helpfulness_avg']} / tone_safety {metrics['judge_tone_safety_avg']}",
            "",
        ]
        low = [r for r in results if r.get("judge") and not r["judge"].get("error") and float(r["judge"]["overall"]) < 4.0]
        if low:
            lines.append(f"低于 4.0 分的用例（{len(low)}）：")
            lines.append("")
            for r in low:
                j = r["judge"]
                lines.append(
                    f"- **{r['id']}** [{r['scenario']}] overall={j['overall']:.2f} "
                    f"({j['faithfulness']}/{j['helpfulness']}/{j['tone_safety']}) — {j.get('reason', '')}"
                )
            lines.append("")

    failed = [r for r in results if not r["passed"]]
    lines += ["", f"## Failed cases ({len(failed)})", ""]
    for r in failed:
        reasons = "; ".join(r["reasons"]) or (r.get("error") or "")
        lines.append(
            f"- **{r['id']}** [{r['ticket_type']}/{r['scenario']}] expected={r['expected_outcome']}"
            f" actual={r['outcome_actual']} — {reasons}"
        )
    lines.append("")
    return "\n".join(lines)
