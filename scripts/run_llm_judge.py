"""Score an existing eval run with LLM-as-judge (no agent re-run needed).

Usage:
    python scripts/run_llm_judge.py --run eval_results/<run_dir> --eval-set v3
    python scripts/run_llm_judge.py --run eval_results/<run_dir>/results.jsonl --cases evals/golden_v3_dev.jsonl

Outputs inside the run directory: judge_results.jsonl, judge_metrics.json, judge_report.md.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from as_agent.eval.judge import LLMJudge, summarize_judge  # noqa: E402
from as_agent.eval.runner import load_cases  # noqa: E402
from as_agent.llm.client import LLMClient  # noqa: E402


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="LLM-as-judge soft scoring for an existing eval run")
    parser.add_argument("--run", required=True, help="eval_results/<run_dir> or path to results.jsonl")
    parser.add_argument("--eval-set", default="v3", choices=["v1", "v2", "v3", "v4", "memory_v1", "long_v1", "safety_v1", "rag_v1"])
    parser.add_argument("--cases", default="", help="comma-separated case jsonl paths (overrides --eval-set)")
    parser.add_argument("--suffix", default="", help="suffix for output files (e.g. _repeat for stability checks)")
    parser.add_argument("--limit", type=int, default=None, help="only judge the first N results (stability checks)")
    args = parser.parse_args()

    run_path = Path(args.run)
    results_path = run_path / "results.jsonl" if run_path.is_dir() else run_path
    out_dir = results_path.parent
    results = [json.loads(line) for line in results_path.open(encoding="utf-8") if line.strip()]
    if args.limit:
        results = results[: args.limit]

    if args.cases:
        case_paths = [Path(p.strip()) for p in args.cases.split(",") if p.strip()]
    else:
        splits = sorted({r.get("split") for r in results if r.get("split") and r.get("split") != "regression"})
        case_paths = [ROOT / "evals" / f"golden_{args.eval_set}_{s}.jsonl" for s in splits]
    cases = {c["id"]: c for c in load_cases(case_paths)}

    llm = LLMClient()
    judge = LLMJudge(llm)
    started = time.perf_counter()
    entries: list[dict] = []
    rows: list[dict] = []
    for r in results:
        case = cases.get(r["id"])
        if case is None:
            continue
        entry = judge.score(case, r)
        entries.append(entry)
        rows.append(
            {
                "id": r["id"],
                "ticket_type": r["ticket_type"],
                "scenario": r["scenario"],
                "rule_passed": r["passed"],
                "rule_reasons": r.get("reasons", []),
                "judge": entry,
            }
        )
        status = "ERR" if entry.get("error") else f"{entry['overall']:.2f}"
        print(f"[JUDGE] {r['id']} {r['scenario']:24s} rule={'PASS' if r['passed'] else 'FAIL'} score={status} {entry.get('reason', '')}", flush=True)

    metrics = summarize_judge(entries)
    metrics.update(
        {
            "judge_model": llm.model,
            "source_results": str(results_path),
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "judge_avg_latency_ms": round(sum(e.get("latency_ms", 0) for e in entries) / max(len(entries), 1), 1),
        }
    )
    suffix = args.suffix
    (out_dir / f"judge_results{suffix}.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + "\n", encoding="utf-8"
    )
    (out_dir / f"judge_metrics{suffix}.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        f"## LLM-as-judge（软评分，{metrics['judge_model']}，1–5 分，仅供参考）",
        "",
        f"- 有效评分 {metrics['judge_cases']} 条（失败 {metrics['judge_errors']} 条），"
        f"overall 均值 **{metrics.get('judge_overall_avg')}**，分布 {metrics.get('judge_overall_distribution')}",
        f"- 分维度均值：faithfulness {metrics.get('judge_faithfulness_avg')} / "
        f"helpfulness {metrics.get('judge_helpfulness_avg')} / tone_safety {metrics.get('judge_tone_safety_avg')}",
        f"- 低于 4.0 分：{metrics.get('judge_below_4_cases', 0)} 条；judge token 合计 {metrics.get('judge_tokens', 0)}",
        "",
    ]
    low = [x for x in rows if x["judge"].get("overall") is not None and x["judge"]["overall"] < 4.0]
    if low:
        lines.append("低于 4.0 分的用例：")
        lines.append("")
        for x in low:
            j = x["judge"]
            lines.append(
                f"- **{x['id']}** [{x['scenario']}] rule={'PASS' if x['rule_passed'] else 'FAIL'} "
                f"overall={j['overall']:.2f} ({j['faithfulness']}/{j['helpfulness']}/{j['tone_safety']}) — {j.get('reason', '')}"
            )
        lines.append("")
    (out_dir / f"judge_report{suffix}.md").write_text("\n".join(lines), encoding="utf-8")

    print("\n=== JUDGE SUMMARY ===")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    print("report:", out_dir / f"judge_report{suffix}.md")


if __name__ == "__main__":
    main()
