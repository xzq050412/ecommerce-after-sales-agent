"""Tool registry for the agent loop.

Tools are discovered from the three MCPServer instances (single source of truth for
names, descriptions and JSON schemas) and invoked in-process via `call_tool`.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from as_agent.mcp_servers import aftersale_server, kb_server, order_server


@dataclass
class ToolInfo:
    name: str
    description: str
    parameters: dict
    server: str


def _run(coro):
    return asyncio.run(coro)


class ToolRegistry:
    def __init__(self, tools: dict[str, ToolInfo]):
        self._tools = tools

    @classmethod
    def from_mcp_servers(cls) -> ToolRegistry:
        servers = {
            "order-mcp": order_server.server,
            "aftersale-mcp": aftersale_server.server,
            "kb-mcp": kb_server.server,
        }
        tools: dict[str, ToolInfo] = {}
        for server_name, server in servers.items():
            for t in _run(server.list_tools()):
                tools[t.name] = ToolInfo(
                    name=t.name,
                    description=t.description or "",
                    parameters=t.input_schema or {"type": "object", "properties": {}},
                    server=server_name,
                )
        return cls(tools)

    def names(self) -> list[str]:
        return list(self._tools)

    def openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in self._tools.values()
        ]

    def call(self, name: str, arguments: dict) -> tuple[str, bool, int]:
        """Call a tool. Returns (result_text, is_error, latency_ms)."""
        started = time.perf_counter()
        tool = self._tools.get(name)
        if tool is None:
            return json.dumps({"ok": False, "error": {"code": "unknown_tool", "message": f"未知工具：{name}"}}, ensure_ascii=False), True, 0
        server = {"order-mcp": order_server.server, "aftersale-mcp": aftersale_server.server, "kb-mcp": kb_server.server}[tool.server]
        try:
            result = _run(server.call_tool(name, arguments or {}))
            text = "\n".join(getattr(block, "text", str(block)) for block in result.content)
            is_error = bool(getattr(result, "is_error", False))
        except Exception as exc:  # tool crashed: report as observation instead of aborting the loop
            text = json.dumps({"ok": False, "error": {"code": "tool_crashed", "message": str(exc)}}, ensure_ascii=False)
            is_error = True
        return text, is_error, int((time.perf_counter() - started) * 1000)


class FaultInjectingRegistry:
    """Wraps a ToolRegistry and injects transient retryable faults with probability `fault_rate`.

    Faults are injected BEFORE the real tool runs, so no side effects happen for
    injected failures. Deterministic given `seed`.
    """

    def __init__(self, base: ToolRegistry, fault_rate: float = 0.0, seed: int = 42):
        import random

        self.base = base
        self.fault_rate = max(0.0, min(float(fault_rate), 1.0))
        self.seed = seed
        self._rng = random.Random(seed)
        self.injected = 0

    def names(self) -> list[str]:
        return self.base.names()

    def openai_tools(self) -> list[dict]:
        return self.base.openai_tools()

    def call(self, name: str, arguments: dict) -> tuple[str, bool, int]:
        if self.fault_rate > 0 and self._rng.random() < self.fault_rate:
            self.injected += 1
            kind = self._rng.choice(["upstream_timeout", "service_unavailable"])
            message = "工具服务响应超时（注入故障），可重试" if kind == "upstream_timeout" else "工具服务暂时不可用（注入故障 5xx），可重试"
            text = json.dumps(
                {"ok": False, "error": {"code": kind, "message": message, "retryable": True}},
                ensure_ascii=False,
            )
            return text, True, 0
        return self.base.call(name, arguments)


class FilteredRegistry:
    """Exposes only a subset of tools (used by multi-agent worker specialization)."""

    def __init__(self, base, allowed: set[str] | None):
        self.base = base
        self.allowed = allowed

    def names(self) -> list[str]:
        return [n for n in self.base.names() if self.allowed is None or n in self.allowed]

    def openai_tools(self) -> list[dict]:
        return [t for t in self.base.openai_tools() if self.allowed is None or t["function"]["name"] in self.allowed]

    def call(self, name: str, arguments: dict) -> tuple[str, bool, int]:
        if self.allowed is not None and name not in self.allowed:
            text = json.dumps(
                {"ok": False, "error": {"code": "tool_not_available_for_route", "message": f"当前专家角色不提供工具 {name}"}},
                ensure_ascii=False,
            )
            return text, True, 0
        return self.base.call(name, arguments)
