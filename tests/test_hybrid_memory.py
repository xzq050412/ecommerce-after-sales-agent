from datetime import timedelta

from sqlalchemy import select

from as_agent.agent.react_agent import AgentConfig, ReActAgent
from as_agent.agent.tools import ToolRegistry
from as_agent.db import base as db_base
from as_agent.db.models import MemoryVector
from as_agent.domain.clock import sim_now
from as_agent.llm.client import LLMResponse, Usage
from as_agent.memory import preferences as pref_store
from as_agent.memory import store as memory_store
from as_agent.memory import vector_store


def test_extract_preferences_and_upsert_conflict(fresh_db):
    prefs = pref_store.extract_preferences("以后叫我张先生就行，回复简洁点，以后默认发顺丰")
    by_key = {p["key"]: p["content"] for p in prefs}
    assert by_key["nickname"] == "用户希望被称呼为：张先生"
    assert "简洁" in by_key["tone"]
    assert by_key["preferred_carrier"] == "用户偏好物流：顺丰"

    # negative phrasing is not a nickname preference; plain messages yield nothing
    assert pref_store.extract_preferences("别叫我先生") == []
    assert pref_store.extract_preferences("这个订单什么时候发货？") == []

    assert pref_store.store_preferences("U-9101", "以后叫我张先生，回复简洁点") == 2
    # identical re-statement does not rewrite
    assert pref_store.store_preferences("U-9101", "以后叫我张先生，回复简洁点") == 0
    # user changes preference: same key overwritten, new value wins
    assert pref_store.store_preferences("U-9101", "以后称呼我李女士，回复详细一点") == 2
    sem = {m["key"]: m["content"] for m in memory_store.recall("U-9101", kind="semantic")}
    assert sem["nickname"] == "用户希望被称呼为：李女士"
    assert "详细" in sem["tone"]

    ctx = memory_store.build_memory_context("U-9101")
    assert "李女士" in ctx and "详细" in ctx
    assert "张先生" not in ctx


def test_vector_memory_record_recall_isolation_and_ttl(fresh_db, monkeypatch):
    monkeypatch.delenv("DISABLE_VECTOR_MEMORY")

    def fake_embed(text: str):
        if any(k in text for k in ("退款", "不喜欢")):
            return [1.0, 0.0, 0.0]
        if any(k in text for k in ("快递", "顺丰", "物流")):
            return [0.0, 1.0, 0.0]
        return [0.0, 0.0, 1.0]

    monkeypatch.setattr(vector_store, "embed_text", fake_embed)

    assert vector_store.record_dialogue("U-A", "衣服不喜欢能退吗", "可以申请七天无理由退款。")
    assert vector_store.record_dialogue("U-B", "我的快递到哪了", "您的快递已到驿站。")

    hits = vector_store.recall_dialogue("U-A", "上次说的不喜欢那个东西后来怎样了")
    assert len(hits) == 1 and hits[0]["score"] >= 0.99
    assert "七天无理由退款" in hits[0]["content"]

    # user isolation: U-B has no refund-related fragment; unrelated query falls below threshold
    assert all("七天无理由退款" not in h["content"] for h in vector_store.recall_dialogue("U-B", "不喜欢能退吗"))
    other = vector_store.recall_dialogue("U-A", "快递物流怎么查")
    assert other == []  # cosine 0 < VECTOR_MIN_SCORE

    # TTL: expired vectors are lazily purged and not recalled
    old = sim_now() - timedelta(days=40)
    assert vector_store.record_dialogue("U-C", "旧对话退款", "旧的退款答复", ttl_days=30, now=old)
    assert vector_store.recall_dialogue("U-C", "退款") == []
    with db_base.session_scope() as s:
        assert s.scalars(select(MemoryVector).where(MemoryVector.user_id == "U-C")).all() == []

    # PII masked before embedding/storage
    assert vector_store.record_dialogue("U-D", "联系我 13812345678 查退款", "好的，已记录退款。")
    with db_base.session_scope() as s:
        row = s.scalars(select(MemoryVector).where(MemoryVector.user_id == "U-D")).first()
        assert "138****5678" in row.content and "13812345678" not in row.content


class _ScriptLLM:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, messages, tools=None, **kw):
        self.calls.append(messages)
        return LLMResponse(content=self.script.pop(0), usage=Usage(10, 5, 15), model="fake", latency_ms=1)


def test_react_agent_preferences_and_vector_recall_across_sessions(fresh_db, monkeypatch):
    monkeypatch.delenv("DISABLE_VECTOR_MEMORY")

    def fake_embed(text: str):
        return [1.0, 0.0] if any(k in text for k in ("快递", "顺丰", "物流")) else [0.0, 1.0]

    monkeypatch.setattr(vector_store, "embed_text", fake_embed)
    registry = ToolRegistry.from_mcp_servers()
    cfg = AgentConfig(use_memory=True)

    # session 1: user states durable preferences -> structured writes + vector dialogue write
    llm1 = _ScriptLLM(["好的张先生，已记住您的偏好。"])
    run1 = ReActAgent(llm1, registry, config=cfg).run_case(
        {"id": "H1", "user_id": "U-9201", "turns": ["以后叫我张先生，回复简洁点，以后默认发顺丰。"], "expected": {}}
    )
    assert run1["memory_written"] == 3
    assert run1["vector_memory_written"] == 1
    sem = {m["key"]: m["content"] for m in memory_store.recall("U-9201", kind="semantic")}
    assert sem["nickname"].endswith("张先生") and sem["preferred_carrier"].endswith("顺丰")

    # session 2: new agent, no history; preferences + semantically recalled dialogue injected into prompt
    llm2 = _ScriptLLM(["张先生您好，您之前办过退款。"])
    run2 = ReActAgent(llm2, registry, config=cfg).run_case(
        {"id": "H2", "user_id": "U-9201", "turns": ["上次我提到的快递偏好是什么"], "expected": {}}
    )
    system_msg = llm2.calls[0][0]["content"]
    assert "张先生" in system_msg and "顺丰" in system_msg
    assert "相关历史对话片段" in system_msg
    assert run2["memory_used"] is True
    assert run2["vector_memory_used"] is True

    # without memory flag nothing is written or injected
    llm3 = _ScriptLLM(["您好，请问有什么可以帮您？"])
    run3 = ReActAgent(llm3, registry, config=AgentConfig(use_memory=False)).run_case(
        {"id": "H3", "user_id": "U-9201", "turns": ["以后叫我王先生"], "expected": {}}
    )
    assert run3["memory_written"] == 0 and run3["vector_memory_written"] == 0
    assert "用户长期记忆" not in llm3.calls[0][0]["content"]


def test_vector_layer_gracefully_degrades_without_embedding(fresh_db, monkeypatch):
    monkeypatch.delenv("DISABLE_VECTOR_MEMORY")
    monkeypatch.setattr(vector_store, "embed_text", lambda text: None)
    assert vector_store.record_dialogue("U-9301", "你好", "您好") is False
    assert vector_store.recall_dialogue("U-9301", "你好") == []
    # disabled switch also short-circuits
    monkeypatch.setenv("DISABLE_VECTOR_MEMORY", "1")
    assert vector_store.record_dialogue("U-9301", "你好", "您好") is False


def test_vector_recall_filters_conflicting_order_fragments(fresh_db, monkeypatch):
    monkeypatch.delenv("DISABLE_VECTOR_MEMORY")
    monkeypatch.setattr(vector_store, "embed_text", lambda text: [1.0, 0.0])

    # two structured tickets for the same user; ORD-0102 is the most recent one
    memory_store.record_episode("U-9401", "ticket-old", "2026-12-20：订单 ORD-0099 办理退款，状态 completed")
    memory_store.record_episode("U-9401", "ticket-new", "2026-12-20：订单 ORD-0102 办理退款，状态 completed")
    vector_store.record_dialogue("U-9401", "订单 ORD-0099 退款", "ORD-0099 已退款")
    vector_store.record_dialogue("U-9401", "订单 ORD-0102 退款", "ORD-0102 已退款")

    ctx = memory_store.build_memory_context("U-9401", query="我之前申请的那个退款到哪一步了？")
    assert "【最近一次】" in ctx and "ORD-0102" in ctx
    # vector snippets mentioning a different order (ORD-0099) are dropped; the latest order's snippet stays
    assert "用户：订单 ORD-0102 退款" in ctx
    assert "用户：订单 ORD-0099 退款" not in ctx

    # an explicit order in the query overrides the latest-ticket anchor
    ctx_old = memory_store.build_memory_context("U-9401", query="订单 ORD-0099 那个退款呢？")
    assert "用户：订单 ORD-0099 退款" in ctx_old
    assert "用户：订单 ORD-0102 退款" not in ctx_old


def test_memory_vectors_table_created_by_init_db(fresh_db):
    with db_base.get_engine().connect() as conn:
        tables = {r[0] for r in conn.exec_driver_sql("select name from sqlite_master where type='table'")}
    assert "memory_vectors" in tables
    # ORM mapping is usable
    with db_base.session_scope() as s:
        assert s.scalars(select(MemoryVector).limit(1)).all() == []
