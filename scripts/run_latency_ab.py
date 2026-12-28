"""Paired latency A/B: full config with vector memory ON vs DISABLE_VECTOR_MEMORY=1.

Each case is executed for both configs back-to-back (order randomized per case with a
fixed seed) to cancel out API time-of-day variance. Each config keeps its own copied
SQLite DB and trace, so memory state evolves identically to two independent full runs.

Usage:
    python scripts/run_latency_ab.py --split dev --eval-set v4 --tag latency_ab
    python scripts/run_latency_ab.py --split dev --eval-set v4 --limit 5 --tag latency_ab_smoke
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import shutil
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select  # noqa: E402

from as_agent.agent.multi_agent import MultiAgentOrchestrator  # noqa: E402
from as_agent.agent.react_agent import AgentConfig  # noqa: E402
from as_agent.agent.tools import ToolRegistry  # noqa: E402
from as_agent.config import get_settings  # noqa: E402
from as_agent.db import base as db_base  # noqa: E402
from as_agent.db.models import Aftersale, Order  # noqa: E402
from as_agent.eval.grader import grade_case  # noqa: E402
from as_agent.eval.runner import compute_metrics, load_cases, render_report  # noqa: E402
from as_agent.llm.client import LLMClient  # noqa: E402
from as_agent.trace.tracer import TraceRecorder, TraceWriter  # noqa: E402

CONFIGS = ("with_vector", "without_vector")


def paired_stats(deltas: list[float], seed: int = 2026, n_boot: int = 2000) -> dict:
    """Paired difference stats (A - B) with a deterministic percentile bootstrap CI."""
    if not deltas:
        return {"n": 0}
    mean = statistics.mean(deltas)
    median = statistics.median(deltas)
    rng = random.Random(seed)
    boot_means: list[float] = []
    boot_medians: list[float] = []
    n = len(deltas)
    for _ in range(n_boot):
        sample = [deltas[rng.randrange(n)] for _ in range(n)]
        boot_means.append(statistics.mean(sample))
        boot_medians.append(statistics.median(sample))
    boot_means.sort()
    boot_medians.sort()

    def ci(vals: list[float]) -> list[float]:
        lo = vals[int(0.025 * (len(vals) - 1))]
        hi = vals[int(0.975 * (len(vals) - 1))]
        return [round(lo, 1), round(hi, 1)]

    return {
        "n": n,
        "mean_delta_ms": round(mean, 1),
        "median_delta_ms": round(median, 1),
        "mean_delta_ci95_ms": ci(boot_means),
        "median_delta_ci95_ms": ci(boot_medians),
        "with_vector_slower_ratio": round(sum(1 for d in deltas if d > 0) / n, 4),
    }


def _run_one(*, agent, case: dict, tracer: TraceRecorder, run_id: str, tracer_writer: TraceWriter) -> dict:
    case_id = case["id"]
    order_id = case.get("order_id")
    with db_base.session_scope() as session:
        before_id = session.scalar(select(Aftersale.id).order_by(Aftersale.id.desc()).limit(1)) or 0
    error: str | None = None
    try:
        run = agent.run_case(case, tracer=tracer)
    except Exception as exc:  # keep the run going; record as failed case
        error = f"{type(exc).__name__}: {exc}"
        run = {
            "final_answers": [], "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "latency_ms": 0, "llm_calls": 0, "steps": 0, "tool_calls": [], "tool_errors": 0,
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
                "id": a.id, "type": a.type, "status": a.status, "amount_cents": a.amount_cents,
                "payload_keys": sorted((a.payload or {}).keys()),
                "issue_type": (a.payload or {}).get("issue_type"),
                "reship_reason": (a.payload or {}).get("reship_reason"),
            }
            for a in new_rows
        ]
        aftersale_rows = new_summary
    one_shot = grade["passed"] and not any(a["type"] == "escalation" for a in aftersale_rows)
    result = {
        "id": case_id, "split": case.get("split"), "ticket_type": case["ticket_type"],
        "scenario": case["scenario"], "order_id": order_id,
        "expected_outcome": case["expected"]["outcome"],
        "expected_amount_cents": case["expected"].get("amount_cents"),
        "expected_cite_any": case["expected"].get("cite_any"),
        "passed": grade["passed"], "reasons": grade["reasons"], "outcome_actual": grade["outcome_actual"],
        "one_shot": one_shot, "new_aftersales": aftersale_rows,
        "usage": run["usage"], "latency_ms": run["latency_ms"], "llm_calls": run["llm_calls"],
        "steps": run["steps"], "tool_calls": run["tool_calls"], "tool_errors": run["tool_errors"],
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
        "route": run.get("route"), "final_answer": "\n---\n".join(run["final_answers"]), "error": error,
    }
    tracer.data["result"] = {"passed": grade["passed"], "reasons": grade["reasons"]}
    tracer_writer.write(tracer.data)
    status = "PASS" if grade["passed"] else "FAIL"
    print(
        f"[{status}] {case_id} {case['ticket_type']:3s} {case['scenario']:24s} "
        f"latency={run['latency_ms']}ms steps={run['steps']:2d} tok={run['usage']['total_tokens']:5d}",
        flush=True,
    )
    return result


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Paired latency A/B: vector memory ON vs DISABLED")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--eval-set", choices=["v1", "v2", "v3", "v4"], default="v4")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--tag", default="latency_ab")
    parser.add_argument("--order-seed", type=int, default=2026)
    parser.add_argument("--out-root", default=str(ROOT / "eval_results"))
    args = parser.parse_args()

    splits = ["dev", "test"] if args.split == "all" else [args.split]
    case_paths = [ROOT / "evals" / f"golden_{args.eval_set}_{s}.jsonl" for s in splits]
    missing = [str(p) for p in case_paths if not p.exists()]
    if missing:
        raise SystemExit(f"missing eval files: {missing}")
    cases = load_cases(case_paths)
    if args.limit:
        cases = cases[: args.limit]

    source_db = ROOT / "data" / "after_sales.db"
    if not source_db.exists():
        raise SystemExit("data/after_sales.db not found — run `python scripts/seed_data.py` first")
    settings = get_settings()
    if not settings.llm_api_key:
        raise SystemExit("LLM_API_KEY is not set — fill it in .env first")

    stamp = f"{datetime.now():%Y%m%d-%H%M%S}_{args.tag}_{args.split}"
    out_dir = Path(args.out_root) / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    trace_dir = ROOT / "traces"
    run_ids = {cfg: f"{stamp}_{cfg}" for cfg in CONFIGS}
    dbs = {cfg: out_dir / cfg / "eval.db" for cfg in CONFIGS}
    writers = {cfg: TraceWriter(trace_dir / f"{run_ids[cfg]}.jsonl", run_id=run_ids[cfg]) for cfg in CONFIGS}
    for cfg in CONFIGS:
        (out_dir / cfg).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_db, dbs[cfg])

    current_engine = None
    urls = {cfg: f"sqlite:///{dbs[cfg].as_posix()}" for cfg in CONFIGS}

    def activate(cfg: str):
        nonlocal current_engine
        if current_engine is not None:
            current_engine.dispose()
        current_engine = db_base.configure_engine(urls[cfg])

    # initialize both DB copies once
    for cfg in CONFIGS:
        activate(cfg)
        db_base.init_db()

    registry = ToolRegistry.from_mcp_servers()
    cfg_obj = AgentConfig(
        use_verifier=True, use_fault_retry=True, use_memory=True, use_context_opt=True,
    )
    agents = {cfg: MultiAgentOrchestrator(LLMClient(), registry, config=cfg_obj) for cfg in CONFIGS}
    original_disable = os.environ.get("DISABLE_VECTOR_MEMORY")
    rng = random.Random(args.order_seed)
    results: dict[str, list[dict]] = {cfg: [] for cfg in CONFIGS}
    paired_rows: list[dict] = []
    t_start = time.perf_counter()
    try:
        for case in cases:
            order = list(CONFIGS)
            rng.shuffle(order)
            by_cfg: dict[str, dict] = {}
            for cfg in order:
                activate(cfg)
                if cfg == "without_vector":
                    os.environ["DISABLE_VECTOR_MEMORY"] = "1"
                else:
                    os.environ.pop("DISABLE_VECTOR_MEMORY", None)
                tracer = TraceRecorder(
                    run_id=run_ids[cfg], case_id=case["id"], model=agents[cfg].llm.model,
                    prompt_version=getattr(agents[cfg], "prompt_version", "unknown"),
                )
                res = _run_one(
                    agent=agents[cfg], case=case, tracer=tracer, run_id=run_ids[cfg], tracer_writer=writers[cfg],
                )
                results[cfg].append(res)
                by_cfg[cfg] = res
            a, b = by_cfg["with_vector"], by_cfg["without_vector"]
            paired_rows.append(
                {
                    "id": case["id"], "scenario": case["scenario"], "order": order,
                    "latency_ms_with_vector": a["latency_ms"], "latency_ms_without_vector": b["latency_ms"],
                    "delta_ms": a["latency_ms"] - b["latency_ms"],
                    "tokens_with_vector": a["usage"]["total_tokens"],
                    "tokens_without_vector": b["usage"]["total_tokens"],
                    "llm_calls_with_vector": a["llm_calls"], "llm_calls_without_vector": b["llm_calls"],
                    "passed_with_vector": a["passed"], "passed_without_vector": b["passed"],
                    "vector_memory_used": a["vector_memory_used"],
                    "with_vector_memory_written": a["vector_memory_written"],
                }
            )
    finally:
        if original_disable is None:
            os.environ.pop("DISABLE_VECTOR_MEMORY", None)
        else:
            os.environ["DISABLE_VECTOR_MEMORY"] = original_disable
        if current_engine is not None:
            current_engine.dispose()

    wall_ms = int((time.perf_counter() - t_start) * 1000)
    for cfg in CONFIGS:
        metrics = compute_metrics(results[cfg])
        metrics.update(
            {
                "run_id": run_ids[cfg], "model": agents[cfg].llm.model,
                "prompt_version": getattr(agents[cfg], "prompt_version", "unknown"),
                "cases": len(results[cfg]), "duration_ms": wall_ms,
                "trace_path": str(writers[cfg].path),
                "finished_at": datetime.now().isoformat(timespec="seconds"),
                "config": cfg,
                "paired_order_seed": args.order_seed,
            }
        )
        with (out_dir / cfg / "metrics.json").open("w", encoding="utf-8") as fh:
            json.dump(metrics, fh, ensure_ascii=False, indent=2)
        with (out_dir / cfg / "results.jsonl").open("w", encoding="utf-8") as fh:
            for r in results[cfg]:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        (out_dir / cfg / "report.md").write_text(render_report(metrics, results[cfg]), encoding="utf-8")

    with (out_dir / "paired_cases.jsonl").open("w", encoding="utf-8") as fh:
        for row in paired_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    m_a = json.loads((out_dir / "with_vector" / "metrics.json").read_text(encoding="utf-8"))
    m_b = json.loads((out_dir / "without_vector" / "metrics.json").read_text(encoding="utf-8"))
    deltas = [r["delta_ms"] for r in paired_rows]
    token_deltas = [r["tokens_with_vector"] - r["tokens_without_vector"] for r in paired_rows]
    used_deltas = [r["delta_ms"] for r in paired_rows if r["vector_memory_used"]]
    unused_deltas = [r["delta_ms"] for r in paired_rows if not r["vector_memory_used"]]
    comparison = {
        "out_dir": str(out_dir),
        "cases": len(paired_rows),
        "paired_order_seed": args.order_seed,
        "wall_ms": wall_ms,
        "with_vector": {
            k: m_a.get(k) for k in (
                "task_success_rate", "passed", "total", "avg_latency_ms", "p50_latency_ms", "p95_latency_ms",
                "avg_tokens_per_case", "avg_llm_calls", "memory_writes", "vector_memory_writes",
                "vector_memory_recall_cases", "context_chars_saved",
            )
        },
        "without_vector": {
            k: m_b.get(k) for k in (
                "task_success_rate", "passed", "total", "avg_latency_ms", "p50_latency_ms", "p95_latency_ms",
                "avg_tokens_per_case", "avg_llm_calls", "memory_writes", "vector_memory_writes",
                "vector_memory_recall_cases", "context_chars_saved",
            )
        },
        "paired_latency_delta_ms": paired_stats(deltas, seed=args.order_seed),
        "paired_token_delta": paired_stats([float(x) for x in token_deltas], seed=args.order_seed),
        "vector_recall_cases": {
            "n": len(used_deltas),
            "mean_delta_ms": round(statistics.mean(used_deltas), 1) if used_deltas else None,
            "median_delta_ms": round(statistics.median(used_deltas), 1) if used_deltas else None,
        },
        "non_vector_recall_cases": {
            "n": len(unused_deltas),
            "mean_delta_ms": round(statistics.mean(unused_deltas), 1) if unused_deltas else None,
            "median_delta_ms": round(statistics.median(unused_deltas), 1) if unused_deltas else None,
        },
    }
    (out_dir / "comparison.json").write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")
    d = comparison["paired_latency_delta_ms"]
    t = comparison["paired_token_delta"]
    lines = [
        f"# Latency A/B — {stamp}",
        "",
        f"- cases={len(paired_rows)}，逐条配对、每组随机先后顺序（order_seed={args.order_seed}），两个独立 DB 副本",
        f"- wall time: {wall_ms / 1000:.1f}s",
        "",
        "| 指标 | with_vector（完整） | without_vector（DISABLE_VECTOR_MEMORY=1） |",
        "|---|---|---|",
        f"| 任务成功率 | {m_a['task_success_rate']:.2%} ({m_a['passed']}/{m_a['total']}) | {m_b['task_success_rate']:.2%} ({m_b['passed']}/{m_b['total']}) |",
        f"| 平均延迟 | {m_a['avg_latency_ms']} ms | {m_b['avg_latency_ms']} ms |",
        f"| P50 / P95 延迟 | {m_a['p50_latency_ms']} / {m_a['p95_latency_ms']} ms | {m_b['p50_latency_ms']} / {m_b['p95_latency_ms']} ms |",
        f"| 平均 token/条 | {m_a['avg_tokens_per_case']} | {m_b['avg_tokens_per_case']} |",
        f"| 平均 LLM 调用 | {m_a['avg_llm_calls']} | {m_b['avg_llm_calls']} |",
        f"| 结构化记忆写入 | {m_a['memory_writes']} | {m_b['memory_writes']} |",
        f"| 向量记忆写入 / 命中用例 | {m_a['vector_memory_writes']} / {m_a['vector_memory_recall_cases']} | {m_b['vector_memory_writes']} / {m_b['vector_memory_recall_cases']} |",
        "",
        "## 配对差值（with_vector − without_vector）",
        "",
        f"- 延迟：mean {d['mean_delta_ms']} ms (95% bootstrap CI {d['mean_delta_ci95_ms']})，"
        f"median {d['median_delta_ms']} ms (CI {d['median_delta_ci95_ms']})，"
        f"with_vector 更慢占比 {d['with_vector_slower_ratio']:.1%}",
        f"- token：mean {t['mean_delta_ms']} (CI {t['mean_delta_ci95_ms']})，median {t['median_delta_ms']}",
        f"- 向量召回命中用例（n={comparison['vector_recall_cases']['n']}）："
        f"mean Δ {comparison['vector_recall_cases']['mean_delta_ms']} ms，median Δ {comparison['vector_recall_cases']['median_delta_ms']} ms",
        f"- 未命中向量召回用例（n={comparison['non_vector_recall_cases']['n']}）："
        f"mean Δ {comparison['non_vector_recall_cases']['mean_delta_ms']} ms，median Δ {comparison['non_vector_recall_cases']['median_delta_ms']} ms",
    ]
    (out_dir / "comparison.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n=== LATENCY A/B SUMMARY ===")
    print(json.dumps(comparison, ensure_ascii=False, indent=2))
    print("comparison:", out_dir / "comparison.md")


if __name__ == "__main__":
    main()
