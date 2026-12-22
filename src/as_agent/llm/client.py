"""OpenAI-compatible LLM client with tool calling, token accounting, latency, retries
and an optional separate small/fast model for routing & rewriting.
"""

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
    """Thin wrapper over the OpenAI-compatible chat completions API.

    Two endpoints:
    - main model (LLM_MODEL) for the ReAct loop / tool calling / final answers
    - optional small model (SMALL_LLM_BASE_URL + SMALL_LLM_API_KEY + SMALL_LLM_MODEL)
      for cheap, low-stakes calls such as the supervisor's routing classification.
      When not configured, small_chat() falls back to the main endpoint with
      LLM_SMALL_MODEL (which defaults to LLM_MODEL).
    """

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
        small_client: Any | None = None,
    ):
        settings = get_settings()
        self.api_key = api_key or settings.llm_api_key
        self.base_url = base_url or settings.llm_base_url
        self.model = model or settings.llm_model
        self.small_model = small_model or settings.small_llm_model or settings.llm_small_model
        self.max_retries = max_retries
        self._client = client or OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=timeout, max_retries=0)

        self.small_base_url = settings.small_llm_base_url
        self.small_api_key = settings.small_llm_api_key
        if small_client is not None:
            self._small_client = small_client
        elif self.small_base_url and self.small_api_key:
            self._small_client = OpenAI(
                api_key=self.small_api_key, base_url=self.small_base_url, timeout=timeout, max_retries=0
            )
        else:
            self._small_client = None

        self.total_usage = Usage()
        self.small_usage = Usage()
        self.calls = 0

    def _chat_with(
        self,
        client: Any,
        model: str,
        messages: list[dict],
        tools: list[dict] | None,
        temperature: float,
        max_tokens: int,
        tool_choice: str,
    ) -> LLMResponse:
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice

        started = time.perf_counter()
        for attempt in range(self.max_retries):
            try:
                completion = client.chat.completions.create(**kwargs)
                break
            except (RateLimitError, APITimeoutError, APIConnectionError, APIStatusError) as exc:
                status = getattr(exc, "status_code", None)
                retryable = isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError)) or (
                    status is not None and status >= 500
                )
                if not retryable or attempt == self.max_retries - 1:
                    raise
                time.sleep(1.5 * (2**attempt))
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
            model=getattr(completion, "model", "") or model,
            latency_ms=latency_ms,
        )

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
        return self._chat_with(
            self._client, model or self.model, messages, tools, temperature, max_tokens, tool_choice
        )

    def small_chat(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int = 200,
    ) -> LLMResponse:
        """Cheap/fast call (no tools) for routing, query rewriting, summaries."""
        client = self._small_client or self._client
        response = self._chat_with(client, self.small_model, messages, None, temperature, max_tokens, "none")
        self.small_usage = self.small_usage + response.usage
        return response
