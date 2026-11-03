"""Provider-neutral types for the LLM gateway (layer 01).

No provider-specific type may appear outside its adapter module.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Role = Literal["system", "user", "assistant", "tool"]
FinishReason = Literal["stop", "length", "tool_calls", "error", "content_filter"]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


class ToolSpec(BaseModel):
    """A tool the model may call (JSON-schema parameters)."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class ChatParams(BaseModel):
    model: str
    temperature: float | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    timeout_s: float = Field(default=30.0, gt=0)
    request_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMResponse(BaseModel):
    message: Message
    usage: Usage
    finish_reason: FinishReason
    latency_ms: float
    provider: str
    model: str
    request_id: str
    cost_estimate_usd: float | None = None


class ToolCallDelta(BaseModel):
    index: int
    id: str | None = None
    name: str | None = None
    arguments_fragment: str = ""


class LLMChunk(BaseModel):
    delta_text: str = ""
    tool_call_deltas: list[ToolCallDelta] = Field(default_factory=list)
    usage: Usage | None = None
    finish_reason: FinishReason | None = None
    provider: str
    model: str
    request_id: str


class EmbeddingResponse(BaseModel):
    vectors: list[list[float]]
    usage: Usage
    provider: str
    model: str
    latency_ms: float
    request_id: str


class LLMError(Exception):
    """Base class for normalized gateway errors."""

    retryable: bool = False

    def __init__(self, message: str, *, provider: str = "", model: str = "") -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model


class LLMTimeoutError(LLMError):
    retryable = True


class LLMRateLimitError(LLMError):
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        model: str = "",
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message, provider=provider, model=model)
        self.retry_after_s = retry_after_s


class LLMServerError(LLMError):
    retryable = True


class LLMBadRequestError(LLMError):
    retryable = False


class LLMUnavailableError(LLMError):
    """Every model in the fallback chain failed, was skipped by its breaker, or ran out of time."""

    retryable = False

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class LLMStreamInterrupted(LLMError):
    """Upstream failed after at least one chunk was delivered. Never retried or spliced."""

    retryable = False
