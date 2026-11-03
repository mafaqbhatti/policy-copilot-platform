"""ResilientLLMClient: retries, circuit breakers and an ordered fallback chain (layer 11).

Wraps any `LLMClient`. Rules (see docs/DECISIONS.md D-037):
- Retry only timeouts, 429 and 5xx (`LLMError.retryable`), with backoff, jitter and Retry-After.
- A bad request is raised as is: another attempt or another model would fail the same way.
- Each (provider, model) has its own breaker; an open breaker is skipped without a call.
- Streaming: failover is transparent only until the first chunk has been handed to the caller.
  After that an error is raised as `LLMStreamInterrupted`; another model's text is never spliced in.
- When nothing in the chain can answer, raise `LLMUnavailableError`.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal, cast, overload

from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import (
    ChatParams,
    EmbeddingResponse,
    LLMChunk,
    LLMError,
    LLMResponse,
    LLMStreamInterrupted,
    LLMUnavailableError,
    Message,
    ToolSpec,
)
from aiplatform.resilience.breaker import BreakerRegistry
from aiplatform.resilience.events import ResilienceStats
from aiplatform.resilience.retry import RetryPolicy, backoff_delay, is_retryable, retry_after_of

Sleep = Callable[[float], Awaitable[None]]


class ResilientLLMClient:
    def __init__(
        self,
        inner: LLMClient,
        *,
        policy: RetryPolicy | None = None,
        breakers: BreakerRegistry | None = None,
        chains: Mapping[str, Sequence[str]] | None = None,
        stats: ResilienceStats | None = None,
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.inner = inner
        self.name = inner.name
        self.policy = policy or RetryPolicy()
        self.breakers = breakers or BreakerRegistry(clock=clock)
        self.chains = {k: tuple(v) for k, v in (chains or {}).items()}
        self.stats = stats or ResilienceStats()
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self._clock = clock

    # -- helpers -----------------------------------------------------------------------------
    def chain_for(self, model: str) -> list[str]:
        out = [model]
        for fallback in self.chains.get(model, ()):
            if fallback not in out:
                out.append(fallback)
        return out

    def _key(self, model: str) -> str:
        return f"{self.name}:{model}"

    def _unavailable(self, last: LLMError | None, deadline_hit: bool) -> LLMUnavailableError:
        wait = max((b.retry_after_s() for b in self.breakers._breakers.values()), default=0.0)
        self.stats.emit("unavailable", last.model if last and last.model else "-")
        why = "deadline" if deadline_hit else "all models failed"
        return LLMUnavailableError(f"no model available ({why})", retry_after_s=wait or None)

    async def _delay_or_skip(
        self, exc: LLMError, attempt: int, deadline: float, model: str
    ) -> bool:
        """Sleep before the next attempt on the same model. False means move on instead."""
        if attempt + 1 >= self.policy.max_attempts:
            return False
        delay = backoff_delay(self.policy, attempt, self._rng, retry_after_of(exc))
        if self._clock() + delay >= deadline:
            return False
        self.stats.emit("retry", model, delay_s=delay)
        await self._sleep(delay)
        return True

    def _params_for(self, params: ChatParams, model: str, deadline: float) -> ChatParams:
        remaining = max(0.001, deadline - self._clock())
        return params.model_copy(
            update={"model": model, "timeout_s": min(params.timeout_s, remaining)}
        )

    # -- chat --------------------------------------------------------------------------------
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
        if stream:
            return self._stream(messages, tools, params)
        return await self._chat(messages, tools, params)

    async def _chat(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] | None, params: ChatParams
    ) -> LLMResponse:
        deadline = self._clock() + self.policy.total_deadline_s
        last: LLMError | None = None
        self.stats.emit("request", params.model)
        for index, model in enumerate(self.chain_for(params.model)):
            breaker = self.breakers.get(self._key(model))
            for attempt in range(self.policy.max_attempts):
                if self._clock() >= deadline:
                    raise self._unavailable(last, True)
                if not breaker.allow():
                    self.stats.emit("breaker_skip", model)
                    break
                try:
                    resp = await self.inner.chat(
                        messages,
                        tools,
                        stream=False,
                        params=self._params_for(params, model, deadline),
                    )
                except LLMError as exc:
                    if not is_retryable(exc):
                        breaker.release()
                        raise
                    last = exc
                    breaker.record_failure()
                    self.stats.emit("failure", model, kind=type(exc).__name__)
                    if await self._delay_or_skip(exc, attempt, deadline, model):
                        continue
                    break
                breaker.record_success()
                if index > 0:
                    self.stats.emit("fallback", model, requested=params.model)
                return resp
        raise self._unavailable(last, self._clock() >= deadline)

    # -- streaming ---------------------------------------------------------------------------
    async def _stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] | None, params: ChatParams
    ) -> AsyncIterator[LLMChunk]:
        deadline = self._clock() + self.policy.total_deadline_s
        last: LLMError | None = None
        self.stats.emit("request", params.model)
        for index, model in enumerate(self.chain_for(params.model)):
            breaker = self.breakers.get(self._key(model))
            for attempt in range(self.policy.max_attempts):
                if self._clock() >= deadline:
                    raise self._unavailable(last, True)
                if not breaker.allow():
                    self.stats.emit("breaker_skip", model)
                    break
                committed = False
                try:
                    it = await self.inner.chat(
                        messages,
                        tools,
                        stream=True,
                        params=self._params_for(params, model, deadline),
                    )
                    try:
                        async for chunk in it:
                            if not committed:
                                committed = True
                                if index > 0:
                                    self.stats.emit("fallback", model, requested=params.model)
                            yield chunk
                    finally:
                        closer = getattr(it, "aclose", None)
                        if closer is not None:
                            await closer()
                except LLMError as exc:
                    if committed:
                        # Tokens already reached the caller: never retry, never switch model.
                        if is_retryable(exc) or isinstance(exc, LLMStreamInterrupted):
                            breaker.record_failure()
                        self.stats.emit("stream_cut", model)
                        if isinstance(exc, LLMStreamInterrupted):
                            raise
                        raise LLMStreamInterrupted(
                            "stream failed after output started", provider=exc.provider, model=model
                        ) from exc
                    # A cut before the first chunk delivered nothing, so it is safe to retry.
                    if not (is_retryable(exc) or isinstance(exc, LLMStreamInterrupted)):
                        breaker.release()
                        raise
                    last = exc
                    breaker.record_failure()
                    self.stats.emit("failure", model, kind=type(exc).__name__)
                    if await self._delay_or_skip(exc, attempt, deadline, model):
                        continue
                    break
                else:
                    breaker.record_success()
                    return
        raise self._unavailable(last, self._clock() >= deadline)

    # -- embeddings --------------------------------------------------------------------------
    async def embed(
        self, texts: Sequence[str], *, model: str, timeout_s: float = 30.0
    ) -> EmbeddingResponse:
        """Retries and a breaker, but no fallback: vectors from another model are incompatible."""
        deadline = self._clock() + self.policy.total_deadline_s
        breaker = self.breakers.get(self._key(f"embed:{model}"))
        last: LLMError | None = None
        for attempt in range(self.policy.max_attempts):
            if self._clock() >= deadline or not breaker.allow():
                break
            try:
                resp = await self.inner.embed(
                    texts,
                    model=model,
                    timeout_s=min(timeout_s, max(0.001, deadline - self._clock())),
                )
            except LLMError as exc:
                if not is_retryable(exc):
                    breaker.release()
                    raise
                last = exc
                breaker.record_failure()
                self.stats.emit("failure", f"embed:{model}", kind=type(exc).__name__)
                if await self._delay_or_skip(exc, attempt, deadline, model):
                    continue
                break
            breaker.record_success()
            return resp
        raise self._unavailable(last, self._clock() >= deadline)


def unwrap(client: Any) -> LLMClient:
    return cast(LLMClient, getattr(client, "inner", client))
