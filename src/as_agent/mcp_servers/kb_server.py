"""kb-mcp: policy knowledge base retrieval (Week 1: BM25 keyword search).

Run standalone (stdio transport):  python -m as_agent.mcp_servers.kb_server
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from as_agent.db.base import session_scope
from as_agent.rag.bm25_index import get_policy_doc as _get_policy_doc
from as_agent.rag.bm25_index import search_policy as _search_policy

server = MCPServer(
    "kb-mcp",
    instructions=(
        "政策知识库检索（只读）。回答任何政策问题前先检索；回答时必须引用返回的 doc_id。"
        "检索结果为空时不要编造规则，应说明暂无依据并转人工或追问。"
    ),
)


@server.tool()
def search_policy(query: str, category: str | None = None, top_k: int = 5) -> dict:
    """按关键词检索售后政策（退货、运费、价保、物流异常、转人工边界等）。返回带 doc_id 的片段，供回答时引用。"""
    with session_scope() as session:
        results = _search_policy(session, query, category=category, top_k=top_k)
        return {"query": query, "category": category, "count": len(results), "results": results}


@server.tool()
def get_policy_doc(doc_id: str) -> dict:
    """按 doc_id 获取完整政策文档（含全部片段）。"""
    with session_scope() as session:
        data = _get_policy_doc(session, doc_id)
        return data if data is not None else {"error": "doc_not_found", "doc_id": doc_id}


if __name__ == "__main__":
    server.run(transport="stdio")
