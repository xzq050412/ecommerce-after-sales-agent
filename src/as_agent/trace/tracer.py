"""Trajectory tracing: every agent run is recorded as one JSON line (JSONL)."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from as_agent.config import PROJECT_ROOT

DEFAULT_TRACE_DIR = PROJECT_ROOT / "traces"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class TraceRecorder:
    """Collects steps of a single agent run (one eval case / one ticket)."""

    def __init__(self, *, run_id: str, case_id: str | None, model: str, prompt_version: str):
        self.data: dict[str, Any] = {
            "run_id": run_id,
            "case_id": case_id,
            "model": model,
            "prompt_version": prompt_version,
            "started_at": _now_iso(),
            "steps": [],
            "final_answers": [],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "latency_ms": 0,
            "tool_errors": 0,
            "result": None,
        }
        self._t0 = time.perf_counter()

    def add_llm_step(self, step: int, response, turn: int) -> None:
        self.data["steps"].append(
            {
                "step": step,
                "turn": turn,
                "type": "llm",
                "content": response.content,
                "tool_calls": [{"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in response.tool_calls],
                "usage": response.usage.as_dict(),
                "latency_ms": response.latency_ms,
                "model": response.model,
            }
        )

    def add_tool_step(self, step: int, name: str, arguments: dict, result_text: str, is_error: bool, latency_ms: int) -> None:
        if is_error:
            self.data["tool_errors"] += 1
        self.data["steps"].append(
            {
                "step": step,
                "type": "tool",
                "name": name,
                "arguments": arguments,
                "result": result_text[:6000],
                "is_error": is_error,
                "latency_ms": latency_ms,
            }
        )

    def finish(self, *, final_answers: list[str], usage: dict, **result: Any) -> dict:
        self.data["final_answers"] = list(final_answers)
        self.data["usage"] = usage
        self.data["latency_ms"] = int((time.perf_counter() - self._t0) * 1000)
        self.data["result"] = result or None
        self.data["finished_at"] = _now_iso()
        return self.data


class TraceWriter:
    """Appends trace records to a JSONL file."""

    def __init__(self, path: Path | str | None = None, run_id: str | None = None):
        run_id = run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
        self.run_id = run_id
        self.path = Path(path) if path else DEFAULT_TRACE_DIR / f"{run_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
