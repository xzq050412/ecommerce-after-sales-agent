"""kb-mcp: policy knowledge base retrieval (hybrid BM25 + vector + rerank).

Run standalone (stdio transport):  python -m as_agent.mcp_servers.kb_server
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from as_agent.db.base import session_scope
from as_agent.rag.bm25_index import get_policy_doc as _get_policy_doc
from as_agent.rag.retriever import search_policy_hybrid

server = MCPServer(
    "kb-mcp",
    instructions=(
        "政策知识库检索（只读）：BM25 + 向量混合召回 + 重排。"
        "回答任何政策、规则、商品属性、时限问题时先检索；回答必须引用返回的 doc_id（如：依据 POL-RET-001）。"
        "count=0 表示没有检索到相关依据——不要编造规则，应说明暂未查到并转人工或请用户补充信息。"
    ),
)


@server.tool()
def search_policy(query: str, category: str | None = None, top_k: int = 4) -> dict:
    """混合检索售后政策（退货、运费、价保、物流异常、商品 FAQ、转人工边界等）。返回带 doc_id 的政策片段；count=0 表示无依据。"""
    with session_scope() as session:
        out = search_policy_hybrid(session, query, category=category, top_k=top_k)
        return {
            "query": query,
            "category": category,
            "retrieval": out["retrieval"],
            "count": len(out["results"]),
            "results": out["results"],
        }


@server.tool()
def get_policy_doc(doc_id: str) -> dict:
    """按 doc_id 获取完整政策文档（含全部片段）。"""
    with session_scope() as session:
        data = _get_policy_doc(session, doc_id)
        return data if data is not None else {"error": "doc_not_found", "doc_id": doc_id}


if __name__ == "__main__":
    server.run(transport="stdio")
