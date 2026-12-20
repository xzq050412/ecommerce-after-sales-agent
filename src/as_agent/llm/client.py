"""OpenAI-compatible LLM client with tool calling, token accounting, latency and retries."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError

from as_agent.config import get_settings


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.prompt_tokens + other.prompt_tokens,
            self.completion_tokens + other.completion_tokens,
            self.total_tokens + other.total_tokens,
        )

    def as_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string as returned by the model


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    latency_ms: int = 0


class LLMClient:
    """Thin wrapper over the OpenAI-compatible chat completions API."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        small_model: str | None = None,
        timeout: float = 90.0,
        max_retries: int = 3,
        client: Any | None = None,
    ):
        settings = get_settings()
        self.api_key = api_key or settings.llm_api_key
        self.base_url = base_url or settings.llm_base_url
        self.model = model or settings.llm_model
        self.small_model = small_model or settings.llm_small_model
        self.max_retries = max_retries
        self._client = client or OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=timeout, max_retries=0)
        self.total_usage = Usage()
        self.calls = 0

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 900,
        tool_choice: str = "auto",
    ) -> LLMResponse:
        kwargs: dict = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice

        started = time.perf_counter()
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                completion = self._client.chat.completions.create(**kwargs)
                break
            except (RateLimitError, APITimeoutError, APIConnectionError, APIStatusError) as exc:
                last_exc = exc
                status = getattr(exc, "status_code", None)
                retryable = isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError)) or (
                    status is not None and status >= 500
                )
                if not retryable or attempt == self.max_retries - 1:
                    raise
                time.sleep(1.5 * (2**attempt))
        else:  # pragma: no cover
            raise last_exc or RuntimeError("LLM call failed")
        latency_ms = int((time.perf_counter() - started) * 1000)

        choice = completion.choices[0].message
        tool_calls: list[ToolCall] = []
        for tc in choice.tool_calls or []:
            tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments or "{}"))
        u = completion.usage
        usage = Usage(
            prompt_tokens=getattr(u, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(u, "completion_tokens", 0) or 0,
            total_tokens=getattr(u, "total_tokens", 0) or 0,
        )
        self.total_usage = self.total_usage + usage
        self.calls += 1
        return LLMResponse(
            content=choice.content or "",
            tool_calls=tool_calls,
            usage=usage,
            model=getattr(completion, "model", "") or kwargs["model"],
            latency_ms=latency_ms,
        )
