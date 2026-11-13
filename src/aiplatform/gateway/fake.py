"""Deterministic FakeLLMProvider: scripted replies, tool calls, stream chunks, injected failures.

Used by every test and by the offline eval runner, so no API keys are ever needed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import uuid
from collections import deque
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal, overload

from pydantic import BaseModel, Field

from aiplatform.gateway.pricing import PriceTable
from aiplatform.gateway.types import (
    ChatParams,
    EmbeddingResponse,
    FinishReason,
    LLMBadRequestError,
    LLMChunk,
    LLMError,
    LLMRateLimitError,
    LLMResponse,
    LLMServerError,
    LLMStreamInterrupted,
    LLMTimeoutError,
    Message,
    ToolCall,
    ToolCallDelta,
    ToolSpec,
    Usage,
)
from aiplatform.textutil import tokenize

FailureKind = Literal["timeout", "rate_limit", "server_error", "bad_request"]
EMBED_DIM = 64


class FakeStep(BaseModel):
    """One scripted model turn. Consumed in order, one per chat() call."""

    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    chunks: list[str] | None = None  # explicit stream chunks; default: split text by words
    fail: FailureKind | None = None  # raise this error instead of answering
    retry_after_s: float | None = None
    fail_after_chunks: int | None = None  # streaming: yield N chunks then fail mid-stream
    delay_s: float = 0.0  # per call (non-stream) or per chunk (stream)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


def _approx_tokens(text: str) -> int:
    return max(1, len(text.split())) if text.strip() else 0


class FakeLLMProvider:
    """Implements LLMClient with no network. Deterministic given the same script."""

    name = "fake"

    def __init__(
        self,
        script: Sequence[FakeStep] | None = None,
        *,
        price_table: PriceTable | None = None,
        embed_dim: int = EMBED_DIM,
    ) -> None:
        self._embed_dim = embed_dim
        self._script: deque[FakeStep] = deque(script or [])
        self._model_scripts: dict[str, deque[FakeStep]] = {}
        self.calls: list[dict[str, Any]] = []
        self.cancelled_streams = 0
        self._prices = price_table
        self._offered_tools: list[str] = []  # tool names offered on the call being served

    def enqueue(self, *steps: FakeStep) -> None:
        self._script.extend(steps)

    def enqueue_for(self, model: str, *steps: FakeStep) -> None:
        """Script steps for one model id only (used for fallback-chain tests). These win over
        the shared script when that model is called."""
        self._model_scripts.setdefault(model, deque()).extend(steps)

    def always_fail(self, model: str, kind: FailureKind, count: int = 1000) -> None:
        self.enqueue_for(model, *[FakeStep(fail=kind) for _ in range(count)])

    # --- internal helpers -------------------------------------------------
    def _next_step(self, messages: Sequence[Message], model: str = "") -> FakeStep:
        own = self._model_scripts.get(model)
        if own:
            return own.popleft()
        if self._script:
            return self._script.popleft()
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        return FakeStep(text=f"FAKE: {last_user}")

    def _raise_failure(self, step: FakeStep, model: str) -> None:
        kind = step.fail
        err: LLMError
        if kind == "timeout":
            err = LLMTimeoutError("fake timeout", provider=self.name, model=model)
        elif kind == "rate_limit":
            err = LLMRateLimitError(
                "fake 429", provider=self.name, model=model, retry_after_s=step.retry_after_s
            )
        elif kind == "server_error":
            err = LLMServerError("fake 5xx", provider=self.name, model=model)
        else:
            err = LLMBadRequestError("fake 400", provider=self.name, model=model)
        raise err

    def _usage(self, step: FakeStep, messages: Sequence[Message], text: str) -> Usage:
        prompt = step.prompt_tokens
        if prompt is None:
            prompt = sum(_approx_tokens(m.content) for m in messages)
        completion = step.completion_tokens
        if completion is None:
            completion = _approx_tokens(text)
        return Usage(prompt_tokens=prompt, completion_tokens=completion)

    # --- LLMClient --------------------------------------------------------
    @overload
    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        stream: Literal[False] = False,
        params: ChatParams,
    ) -> LLMResponse: ...

    @overload
    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        stream: Literal[True],
        params: ChatParams,
    ) -> AsyncIterator[LLMChunk]: ...

    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        stream: bool = False,
        params: ChatParams,
    ) -> LLMResponse | AsyncIterator[LLMChunk]:
        request_id = params.request_id or f"fake-{uuid.uuid4().hex[:12]}"
        self.calls.append(
            {
                "messages": [m.model_copy(deep=True) for m in messages],
                "tools": [t.name for t in tools or []],
                "stream": stream,
                "model": params.model,
                "max_tokens": params.max_tokens,
                "request_id": request_id,
            }
        )
        self._offered_tools = [t.name for t in tools or []]
        step = self._next_step(messages, params.model)
        if stream:
            return self._stream(step, messages, params, request_id)
        if step.delay_s:
            try:
                await asyncio.wait_for(asyncio.sleep(step.delay_s), timeout=params.timeout_s)
            except TimeoutError as exc:
                raise LLMTimeoutError(
                    "fake call exceeded timeout", provider=self.name, model=params.model
                ) from exc
        if step.fail:
            self._raise_failure(step, params.model)
        finish: FinishReason = "tool_calls" if step.tool_calls else "stop"
        usage = self._usage(step, messages, step.text)
        cost = self._prices.estimate(params.model, usage) if self._prices else None
        return LLMResponse(
            message=Message(role="assistant", content=step.text, tool_calls=step.tool_calls),
            usage=usage,
            finish_reason=finish,
            latency_ms=step.delay_s * 1000.0,
            provider=self.name,
            model=params.model,
            request_id=request_id,
            cost_estimate_usd=cost,
        )

    async def _stream(
        self,
        step: FakeStep,
        messages: Sequence[Message],
        params: ChatParams,
        request_id: str,
    ) -> AsyncIterator[LLMChunk]:
        model = params.model
        if step.fail and step.fail_after_chunks is None:
            self._raise_failure(step, model)
        pieces = step.chunks
        if pieces is None:
            pieces = re.findall(r"\S+\s*", step.text) if step.text else []
        sent = 0
        try:
            for piece in pieces:
                if (
                    step.fail
                    and step.fail_after_chunks is not None
                    and sent >= step.fail_after_chunks
                ):
                    raise LLMStreamInterrupted(
                        "fake stream cut mid-flight", provider=self.name, model=model
                    )
                if step.delay_s:
                    await asyncio.sleep(step.delay_s)
                sent += 1
                yield LLMChunk(
                    delta_text=piece, provider=self.name, model=model, request_id=request_id
                )
            if step.fail and step.fail_after_chunks is not None and sent >= step.fail_after_chunks:
                raise LLMStreamInterrupted(
                    "fake stream cut mid-flight", provider=self.name, model=model
                )
            for index, call in enumerate(step.tool_calls):
                yield LLMChunk(
                    tool_call_deltas=[
                        ToolCallDelta(
                            index=index,
                            id=call.id,
                            name=call.name,
                            arguments_fragment=json.dumps(call.arguments, sort_keys=True),
                        )
                    ],
                    provider=self.name,
                    model=model,
                    request_id=request_id,
                )
            text = "".join(pieces)
            usage = self._usage(step, messages, text)
            yield LLMChunk(
                usage=usage,
                finish_reason="tool_calls" if step.tool_calls else "stop",
                provider=self.name,
                model=model,
                request_id=request_id,
            )
        except asyncio.CancelledError:
            self.cancelled_streams += 1
            raise
        except GeneratorExit:
            self.cancelled_streams += 1
            raise

    async def embed(
        self, texts: Sequence[str], *, model: str, timeout_s: float = 30.0
    ) -> EmbeddingResponse:
        vectors = [fake_embedding(t, self._embed_dim) for t in texts]
        return EmbeddingResponse(
            vectors=vectors,
            usage=Usage(prompt_tokens=sum(_approx_tokens(t) for t in texts)),
            provider=self.name,
            model=model,
            latency_ms=0.0,
            request_id=f"fake-emb-{uuid.uuid4().hex[:12]}",
        )


def fake_embedding(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Deterministic bag-of-words hashing embedding (L2-normalised). Test-only."""
    vec = [0.0] * dim
    for token in tokenize(text):
        digest = hashlib.sha256(token.encode()).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return vec
    return [v / norm for v in vec]
