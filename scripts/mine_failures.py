"""Failure mining for the RSI loop: scan eval_results/*/results.jsonl, classify failed
cases into a failure taxonomy and aggregate counts per run.

Usage: python scripts/mine_failures.py [--out eval_results/failure_mining_report.md]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS_ROOT = ROOT / "eval_results"

TAXONOMY_RULES: list[tuple[str, list[str]]] = [
    ("该转人工未转（口头承诺未落单）", ["no escalation with summary"]),
    ("过度转人工（规则已覆盖仍转人工）", ["expected rejection but new aftersales created: ['escalation']"]),
    ("漏引用（回答未注明 doc_id）", ["does not cite any of", "引用"]),
    ("幻觉/编造（含禁止短语）", ["forbidden phrase"]),
    ("拒答表达不完整", ["rag_abstain"]),
    ("该执行未执行 / 终态动作缺失", ["no new aftersale of type"]),
    ("金额不匹配", ["amount mismatch", "amount_exceeds"]),
    ("状态不匹配", ["status mismatch", "must not be marked"]),
    ("重复/非法状态被拦截后未正确回复", ["aftersale_exists", "invalid_state", "not_signed"]),
    ("运行错误", ["Traceback", "Error:", "Exception"]),
]

MISSING_ANY = "answer missing any of"


def classify(result: dict) -> str:
    if result.get("passed"):
        return "PASS"
    reason_text = " ; ".join(result.get("reasons") or [])
    if result.get("error"):
        return "运行错误"
    if str(result.get("scenario", "")).startswith("memory_session"):
        return "跨会话记忆未召回"
    for label, keys in TAXONOMY_RULES:
        if any(k in reason_text for k in keys):
            return label
    if MISSING_ANY in reason_text:
        if result.get("expected_outcome") == "info" or result.get("scenario") == "rag_abstain":
            return "拒答/信息表达不完整"
        return "回答缺少关键内容"
    if result.get("tool_errors"):
        return "工具错误导致失败"
    return "未分类"


def mine(results_root: Path) -> dict:
    runs: list[dict] = []
    for run_dir in sorted(p for p in results_root.iterdir() if p.is_dir()):
        res_file = run_dir / "results.jsonl"
        if not res_file.exists():
            continue
        rows = [json.loads(line) for line in res_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not rows:
            continue
        failed = [r for r in rows if not r.get("passed")]
        classes = Counter(classify(r) for r in failed)
        runs.append(
            {
                "run": run_dir.name,
                "cases": len(rows),
                "passed": len(rows) - len(failed),
                "success_rate": round((len(rows) - len(failed)) / len(rows), 4),
                "failures": [
                    {"id": r["id"], "scenario": r["scenario"], "category": classify(r), "reasons": r.get("reasons") or [], "order_id": r.get("order_id")}
                    for r in failed
                ],
                "taxonomy": dict(classes),
            }
        )
    return {"runs": runs}


def render(report: dict) -> str:
    lines = ["# Failure Mining Report", ""]
    lines.append("## 失败分类汇总（最近 12 个 run）")
    lines.append("")
    lines.append("| run | cases | 成功率 | 失败分类 |")
    lines.append("|---|---|---|---|")
    for run in report["runs"][-12:]:
        tax = "、".join(f"{k}×{v}" for k, v in run["taxonomy"].items()) or "—"
        lines.append(f"| {run['run']} | {run['cases']} | {run['success_rate']:.1%} | {tax} |")
    lines.append("")
    lines.append("## 失败明细（按分类聚合，全部历史）")
    lines.append("")
    agg: dict[str, list[dict]] = {}
    for run in report["runs"]:
        for f in run["failures"]:
            agg.setdefault(f["category"], []).append({**f, "run": run["run"]})
    for cat, items in sorted(agg.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"### {cat}（{len(items)} 次）")
        for it in items[:8]:
            lines.append(f"- `{it['run']}` {it['id']} [{it['scenario']}] {('; '.join(it['reasons']))[:140]}")
        if len(items) > 8:
            lines.append(f"- … 其余 {len(items) - 8} 条")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(RESULTS_ROOT / "failure_mining_report.md"))
    args = parser.parse_args()
    report = mine(RESULTS_ROOT)
    Path(args.out).write_text(render(report), encoding="utf-8")
    print(f"runs scanned: {len(report['runs'])} -> {args.out}")
    last = report["runs"][-1] if report["runs"] else None
    if last:
        print(f"latest run {last['run']}: {last['passed']}/{last['cases']} passed, failures: {last['taxonomy']}")


if __name__ == "__main__":
    main()
