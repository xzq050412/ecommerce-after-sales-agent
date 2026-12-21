"""Run the RSI regression probes (evals/regression_v1.jsonl) with the final agent stack.

Usage: python scripts/run_regression_probes.py --stage before|after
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

from as_agent.agent.multi_agent import MultiAgentOrchestrator  # noqa: E402
from as_agent.agent.react_agent import AgentConfig  # noqa: E402
from as_agent.agent.tools import ToolRegistry  # noqa: E402
from as_agent.db import base as db_base  # noqa: E402
from as_agent.eval.runner import load_cases, run_eval  # noqa: E402
from as_agent.llm.client import LLMClient  # noqa: E402


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", default="probe")
    args = parser.parse_args()

    cases = load_cases([ROOT / "evals" / "regression_v1.jsonl"])
    run_id = f"{datetime.now():%Y%m%d-%H%M%S}_probes_{args.stage}"
    out_dir = ROOT / "eval_results" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "data" / "after_sales.db", out_dir / "probes.db")
    db_base.configure_engine(f"sqlite:///{(out_dir / 'probes.db').as_posix()}")
    db_base.init_db()

    llm = LLMClient()
    registry = ToolRegistry.from_mcp_servers()
    cfg = AgentConfig(use_verifier=True, use_fault_retry=True, use_memory=True, use_context_opt=True)
    agent = MultiAgentOrchestrator(llm, registry, config=cfg)
    outcome = run_eval(
        cases=cases, agent=agent, model_name=llm.model, output_dir=out_dir,
        trace_path=ROOT / "traces" / f"{run_id}.jsonl", run_id=run_id,
    )
    m = outcome["metrics"]
    print("\n=== SUMMARY ===")
    print(json.dumps({k: m[k] for k in ("run_id", "cases", "task_success_rate", "passed", "total", "avg_tokens_per_case", "verifier_triggers")}, ensure_ascii=False, indent=2))
    print("report:", out_dir / "report.md")


if __name__ == "__main__":
    main()
