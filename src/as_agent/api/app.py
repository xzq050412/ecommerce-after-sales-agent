"""FastAPI service exposing the after-sales agent over HTTP.

Run:  uvicorn as_agent.api.app:app --port 8000
Endpoints:
  POST /api/chat            run one user message (with optional history) through the agent
  GET  /api/traces/{id}     fetch the stored execution trace of a chat turn
  GET  /api/orders/{id}     order detail + logistics
  GET  /api/aftersales      recent aftersales (optionally filtered by user_id)
  GET  /api/health          liveness + current config summary
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import select

from as_agent.agent.multi_agent import MultiAgentOrchestrator
from as_agent.agent.react_agent import PROMPT_VERSION as RAG_PROMPT_VERSION
from as_agent.agent.react_agent import AgentConfig
from as_agent.agent.tools import ToolRegistry
from as_agent.config import PROJECT_ROOT, get_settings
from as_agent.db import base as db_base
from as_agent.db.models import Aftersale
from as_agent.domain import queries, rules
from as_agent.llm.client import LLMClient
from as_agent.trace.tracer import TraceRecorder

DEFAULT_TRACE_FILE = PROJECT_ROOT / "traces" / "api_traces.jsonl"


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class HistoryMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    user_id: str | None = Field(default=None, max_length=16)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=30)


class AftersaleOut(BaseModel):
    id: int
    type: str
    status: str
    amount_cents: int
    order_id: str | None = None
    reason: str | None = None


class ChatResponse(BaseModel):
    trace_id: str
    answer: str
    route: str | None = None
    prompt_version: str
    usage: dict
    latency_ms: int
    llm_calls: int
    tool_calls: list[dict]
    verifier_triggered: int = 0
    verifier_codes: list[str] = Field(default_factory=list)
    memory_used: bool = False
    memory_written: int = 0
    context_chars_saved: int = 0
    new_aftersales: list[AftersaleOut]
    steps: list[dict]
    subtasks: list[dict] = Field(default_factory=list)


class ChatMessageOut(ChatResponse):
    created_at: str


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def _default_agent() -> MultiAgentOrchestrator:
    # create missing tables (e.g. memory_items/experiences added after an older DB was seeded)
    db_base.init_db()
    cfg = AgentConfig(use_verifier=True, use_fault_retry=True, use_memory=True, use_context_opt=True)
    return MultiAgentOrchestrator(LLMClient(), ToolRegistry.from_mcp_servers(), config=cfg)


def create_app(
    *,
    agent_factory: Callable[[], Any] | None = None,
    trace_file: Path | str | None = None,
) -> FastAPI:
    app = FastAPI(
        title="E-commerce After-Sales Agent API",
        version="1.1.0",
        description="HTTP wrapper around the multi-agent after-sales assistant (self-built simulation environment).",
    )
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )
    trace_path = Path(trace_file) if trace_file else DEFAULT_TRACE_FILE
    state: dict[str, Any] = {"agent": None}

    def get_agent():
        if agent_factory is not None:
            return agent_factory()
        if state["agent"] is None:
            state["agent"] = _default_agent()
        return state["agent"]

    def save_trace(record: dict) -> None:
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        with trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def find_trace(trace_id: str) -> dict | None:
        if not trace_path.exists():
            return None
        # scan the JSONL (small files in practice)
        with trace_path.open(encoding="utf-8") as fh:
            for line in fh:
                if trace_id not in line:
                    continue
                record = json.loads(line)
                if record.get("trace_id") == trace_id:
                    return record
        return None

    @app.get("/api/health")
    def health() -> dict:
        settings = get_settings()
        agent = get_agent() if agent_factory is not None else state["agent"]
        return {
            "status": "ok",
            "time": datetime.now().isoformat(timespec="seconds"),
            "llm_model": settings.llm_model,
            "small_llm_model": (settings.small_llm_model or settings.llm_small_model) if (settings.small_llm_api_key and settings.small_llm_base_url) else settings.llm_model,
            "embedding_model": settings.embedding_model,
            "rerank_model": settings.rerank_model,
            "prompt_version": getattr(agent, "prompt_version", "unknown") if agent is not None else "lazy-init",
            "default_prompt_version": f"multi-v3/{RAG_PROMPT_VERSION}",
        }

    @app.post("/api/chat", response_model=ChatResponse)
    def chat(req: ChatRequest) -> ChatResponse:
        agent = get_agent()
        trace_id = uuid.uuid4().hex[:12]
        with db_base.session_scope() as session:
            before_id = session.scalar(select(Aftersale.id).order_by(Aftersale.id.desc()).limit(1)) or 0

        case = {
            "id": trace_id,
            "turns": [req.message],
            "user_id": req.user_id,
            "order_id": None,
            "expected": {},
            "history": [h.model_dump() for h in req.history[-12:]],
        }
        model_name = getattr(getattr(agent, "llm", None), "model", None) or get_settings().llm_model
        tracer = TraceRecorder(
            run_id=trace_id,
            case_id=trace_id,
            model=model_name,
            prompt_version=getattr(agent, "prompt_version", "unknown"),
        )
        try:
            run = agent.run_case(case, tracer=tracer)
        except Exception as exc:  # surface a clean HTTP error instead of a stack trace
            raise HTTPException(status_code=502, detail=f"agent_failed: {type(exc).__name__}: {exc}") from exc

        with db_base.session_scope() as session:
            new_rows = list(
                session.scalars(select(Aftersale).where(Aftersale.id > before_id).order_by(Aftersale.id)).all()
            )
            new_aftersales = [
                AftersaleOut(
                    id=a.id, type=a.type, status=a.status, amount_cents=a.amount_cents,
                    order_id=a.order_id, reason=a.reason,
                )
                for a in new_rows
            ]

        response = ChatResponse(
            trace_id=trace_id,
            answer="\n".join(run.get("final_answers") or []),
            route=run.get("route"),
            prompt_version=run.get("prompt_version") or getattr(agent, "prompt_version", "unknown"),
            usage=run.get("usage") or {},
            latency_ms=int(run.get("latency_ms") or 0),
            llm_calls=int(run.get("llm_calls") or 0),
            tool_calls=run.get("tool_calls") or [],
            verifier_triggered=int(run.get("verifier_triggered") or 0),
            verifier_codes=list(run.get("verifier_codes") or []),
            memory_used=bool(run.get("memory_used")),
            memory_written=int(run.get("memory_written") or 0),
            context_chars_saved=int(run.get("context_chars_saved") or 0),
            new_aftersales=new_aftersales,
            steps=list(tracer.data.get("steps") or []),
            subtasks=list(run.get("subtasks") or []),
        )
        save_trace({"trace_id": trace_id, "created_at": datetime.now().isoformat(timespec="seconds"), **response.model_dump()})
        return response

    @app.get("/api/traces/{trace_id}", response_model=ChatMessageOut)
    def get_trace(trace_id: str) -> ChatMessageOut:
        record = find_trace(trace_id)
        if record is None:
            raise HTTPException(status_code=404, detail="trace_not_found")
        return ChatMessageOut(**record)

    @app.get("/api/orders/{order_id}")
    def get_order(order_id: str) -> dict:
        with db_base.session_scope() as session:
            order = queries.get_order(session, order_id)
            if order is None:
                raise HTTPException(status_code=404, detail="order_not_found")
            logistics = rules.get_logistics_summary(session, order_id)
        return {"order": order, "logistics": logistics}

    @app.get("/api/aftersales")
    def list_aftersales(
        user_id: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict:
        with db_base.session_scope() as session:
            stmt = select(Aftersale).order_by(Aftersale.id.desc()).limit(limit)
            if user_id:
                stmt = select(Aftersale).where(Aftersale.user_id == user_id).order_by(Aftersale.id.desc()).limit(limit)
            rows = list(session.scalars(stmt).all())
            return {
                "count": len(rows),
                "items": [
                    {
                        "id": a.id, "user_id": a.user_id, "order_id": a.order_id, "type": a.type,
                        "status": a.status, "amount_cents": a.amount_cents, "reason": a.reason,
                        "created_at": a.created_at.isoformat(sep=" ", timespec="seconds"),
                    }
                    for a in rows
                ],
            }

    return app


app = create_app()
