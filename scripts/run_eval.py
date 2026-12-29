"""Run an evaluation against a copied database.

Example:
    python scripts/run_eval.py --split dev --tag baseline
    python scripts/run_eval.py --split test --tag baseline --limit 10

Each run copies data/after_sales.db to eval_results/<run_name>/eval.db so the main
database stays pristine. Outputs: metrics.json, report.md, results.jsonl, traces JSONL.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from as_agent.agent.baseline import BaselineAgent  # noqa: E402
from as_agent.agent.multi_agent import MultiAgentOrchestrator  # noqa: E402
from as_agent.agent.react_agent import AgentConfig, ReActAgent  # noqa: E402
from as_agent.agent.tools import FaultInjectingRegistry, ToolRegistry  # noqa: E402
from as_agent.config import get_settings  # noqa: E402
from as_agent.db import base as db_base  # noqa: E402
from as_agent.eval.judge import LLMJudge  # noqa: E402
from as_agent.eval.runner import load_cases, run_eval  # noqa: E402
from as_agent.llm.client import LLMClient  # noqa: E402


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Run baseline evaluation")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--eval-set", choices=["v1", "v2", "v3", "v4", "memory_v1", "long_v1", "safety_v1", "rag_v1"], default="v1")
    parser.add_argument("--agent", choices=["baseline", "rag"], default="baseline")
    parser.add_argument("--tag", default="baseline")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out-root", default=str(ROOT / "eval_results"))
    parser.add_argument("--fault-rate", type=float, default=0.0, help="inject transient tool faults with this probability")
    parser.add_argument("--fault-seed", type=int, default=42, help="random seed for fault injection")
    parser.add_argument("--verifier", action="store_true", help="enable deterministic verifier on final answers")
    parser.add_argument("--fault-retry", action="store_true", help="retry retryable tool errors before showing to the model")
    parser.add_argument("--experience", action="store_true", help="enable runtime experience store (record + inject)")
    parser.add_argument("--memory", action="store_true", help="enable long-term memory (episodic + semantic)")
    parser.add_argument("--context-opt", action="store_true", help="enable tool-result compression and history trimming")
    parser.add_argument("--multi-agent", action="store_true", help="use supervisor + specialized worker agents")
    parser.add_argument("--llm-judge", action="store_true", help="add LLM-as-judge soft scores (1-5) per case")
    args = parser.parse_args()

    splits = ["dev", "test"] if args.split == "all" else [args.split]
    case_paths = [ROOT / "evals" / f"golden_{args.eval_set}_{s}.jsonl" for s in splits]
    missing = [str(p) for p in case_paths if not p.exists()]
    if missing:
        raise SystemExit(f"missing eval files: {missing} — run `python scripts/build_eval_set.py` first")
    cases = load_cases(case_paths)

    source_db = ROOT / "data" / "after_sales.db"
    if not source_db.exists():
        raise SystemExit("data/after_sales.db not found — run `python scripts/seed_data.py` first")

    settings = get_settings()
    if not settings.llm_api_key:
        raise SystemExit("LLM_API_KEY is not set — fill it in .env first")

    run_name = f"{datetime.now():%Y%m%d-%H%M%S}_{args.tag}_{args.split}"
    out_dir = Path(args.out_root) / run_name
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_db = out_dir / "eval.db"
    shutil.copyfile(source_db, eval_db)
    db_base.configure_engine(f"sqlite:///{eval_db.as_posix()}")
    db_base.init_db()

    registry: ToolRegistry | FaultInjectingRegistry = ToolRegistry.from_mcp_servers()
    if args.fault_rate > 0:
        registry = FaultInjectingRegistry(registry, fault_rate=args.fault_rate, seed=args.fault_seed)
    llm = LLMClient()
    cfg = AgentConfig(
        use_verifier=args.verifier,
        use_fault_retry=args.fault_retry,
        use_experience=args.experience,
        use_memory=args.memory,
        use_context_opt=args.context_opt,
    )
    if args.agent == "baseline":
        agent = BaselineAgent(llm, registry)
    elif args.multi_agent:
        agent = MultiAgentOrchestrator(llm, registry, config=cfg)
    else:
        agent = ReActAgent(llm, registry, config=cfg)
    trace_path = ROOT / "traces" / f"{run_name}.jsonl"
    judge = LLMJudge(LLMClient()) if args.llm_judge else None

    outcome = run_eval(
        cases=cases,
        agent=agent,
        model_name=llm.model,
        output_dir=out_dir,
        trace_path=trace_path,
        run_id=run_name,
        limit=args.limit,
        judge=judge,
    )
    metrics = outcome["metrics"]
    summary_keys = (
        "run_id", "model", "prompt_version", "cases", "task_success_rate", "one_shot_resolution_rate",
        "key_action_amount_accuracy", "handoff_rate", "avg_tokens_per_case", "avg_llm_calls",
        "p50_latency_ms", "p95_latency_ms", "tool_errors", "citation_accuracy",
        "fault_recovery_rate", "fault_rate", "fault_seed", "fault_injected",
        "fault_affected_calls", "persistent_fault_errors", "recovered_tool_calls", "verifier_triggers",
        "context_chars_saved", "memory_writes",
    )
    if args.llm_judge:
        summary_keys += (
            "judge_cases", "judge_errors", "judge_overall_avg", "judge_faithfulness_avg",
            "judge_helpfulness_avg", "judge_tone_safety_avg", "judge_below_4_cases", "judge_tokens",
        )
    summary = {k: metrics.get(k) for k in summary_keys}
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"report: {out_dir / 'report.md'}")


if __name__ == "__main__":
    main()
