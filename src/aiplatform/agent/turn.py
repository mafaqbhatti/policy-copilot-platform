"""One streamed chat turn: run record, generation, persistence, accounting, `done` event.

Persistence runs in `finally`, so the run is recorded even if the client drops mid-stream.
`done` is only emitted after persistence, so `done` implies "the run is stored".
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Sequence

from aiplatform.agent.events import (
    CitationInfo,
    DoneEvent,
    DoneUsage,
    ErrorEvent,
    Event,
    RunStatus,
    TokenEvent,
)
from aiplatform.agent.run_store import RunRecord, RunStore
from aiplatform.agent.stream import Emitter, GenerationResult, GenerationStream
from aiplatform.api.context import RequestContext
from aiplatform.gateway.types import ChatParams, Message, ToolSpec
from aiplatform.observability.generations import (
    GenerationRecord,
    GenerationRecorder,
    NullGenerationRecorder,
)
from aiplatform.observability.logging import get_logger
from aiplatform.observability.tracing import Observability, set_attribute
from aiplatform.observability.usage import UsageEntry, UsageRecorder

log = get_logger("turn")


class TurnRunner:
    def __init__(
        self,
        generation: GenerationStream,
        runs: RunStore,
        usage: UsageRecorder,
        obs: Observability,
        generations: GenerationRecorder | None = None,
    ) -> None:
        self._generations: GenerationRecorder = generations or NullGenerationRecorder()
        self._gen = generation
        self._runs = runs
        self._usage = usage
        self._obs = obs

    async def stream(
        self,
        ctx: RequestContext,
        conversation_id: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None,
        params: ChatParams,
        *,
        prompt_attributes: dict[str, str] | None = None,
        citations: Sequence[CitationInfo] = (),
    ) -> AsyncIterator[Event]:
        run_id = uuid.uuid4().hex
        await self._runs.create(
            RunRecord(
                run_id=run_id,
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                conversation_id=conversation_id,
                model=params.model,
                prompt_hash=(prompt_attributes or {}).get("prompt.hash", ""),
            )
        )
        result = GenerationResult()
        emitter = Emitter(run_id)
        started = time.monotonic()
        persisted = True
        with self._obs.span(
            "chat.turn",
            {
                "trace_id": ctx.trace_id,
                "tenant_id": ctx.tenant_id,
                "user_id": ctx.user_id,
                "run_id": run_id,
                **(prompt_attributes or {}),
            },
        ) as span:
            try:
                async for event in self._gen.run(
                    run_id, messages, tools, params, result, emitter=emitter
                ):
                    yield event
            finally:
                persisted = await self._persist(ctx, run_id, result)
                self._record_generation(
                    ctx,
                    run_id,
                    result,
                    prompt_attributes or {},
                    (time.monotonic() - started) * 1000.0,
                )
                set_attribute(span, "run.state", result.state)
            if not persisted:
                yield ErrorEvent(
                    run_id=run_id,
                    seq=emitter.next_seq(),
                    code="persistence_failed",
                    message="The response could not be saved.",
                )
            yield DoneEvent(
                run_id=run_id,
                seq=emitter.next_seq(),
                status="error" if not persisted else _status(result),
                usage=DoneUsage(
                    prompt_tokens=result.usage.prompt_tokens,
                    completion_tokens=result.usage.completion_tokens,
                    total_tokens=result.usage.total_tokens,
                    cost_estimate_usd=result.cost_estimate_usd,
                ),
                citations=list(citations) if result.state == "completed" else [],
            )

    async def canned(
        self,
        ctx: RequestContext,
        conversation_id: str,
        text: str,
        *,
        prompt_attributes: dict[str, str] | None = None,
    ) -> AsyncIterator[Event]:
        """A fixed reply with no model call (e.g. "I don't know"): still a persisted run."""
        run_id = uuid.uuid4().hex
        await self._runs.create(
            RunRecord(
                run_id=run_id,
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                conversation_id=conversation_id,
                prompt_hash=(prompt_attributes or {}).get("prompt.hash", ""),
            )
        )
        result = GenerationResult(state="completed", text=text, complete=True, provider="none")
        emitter = Emitter(run_id)
        started = time.monotonic()
        with self._obs.span(
            "chat.turn",
            {
                "trace_id": ctx.trace_id,
                "tenant_id": ctx.tenant_id,
                "run_id": run_id,
                "canned": True,
            },
        ):
            yield TokenEvent(run_id=run_id, seq=emitter.next_seq(), text=text)
            persisted = await self._persist(ctx, run_id, result)
            self._record_generation(
                ctx, run_id, result, prompt_attributes or {}, (time.monotonic() - started) * 1000.0
            )
            yield DoneEvent(
                run_id=run_id,
                seq=emitter.next_seq(),
                status="completed" if persisted else "error",
                usage=DoneUsage(),
            )

    def _record_generation(
        self,
        ctx: RequestContext,
        run_id: str,
        result: GenerationResult,
        prompt_attributes: dict[str, str],
        latency_ms: float,
    ) -> None:
        try:
            self._generations.record(
                GenerationRecord(
                    run_id=run_id,
                    trace_id=ctx.trace_id,
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    model=result.model,
                    provider=result.provider,
                    state="cancelled" if result.state == "running" else result.state,
                    prompt_ids=prompt_attributes.get("prompt.ids", ""),
                    prompt_versions=prompt_attributes.get("prompt.versions", ""),
                    prompt_hash=prompt_attributes.get("prompt.hash", ""),
                    prompt_tokens=result.usage.prompt_tokens,
                    completion_tokens=result.usage.completion_tokens,
                    cost_estimate_usd=result.cost_estimate_usd,
                    latency_ms=latency_ms,
                    ttft_ms=result.ttft_ms,
                    error_code=result.error_code,
                )
            )
        except Exception:
            log.warning("generation record failed", extra={"run_id": run_id})

    async def _persist(self, ctx: RequestContext, run_id: str, result: GenerationResult) -> bool:
        state = "cancelled" if result.state == "running" else result.state
        try:
            await asyncio.shield(
                self._runs.finalize(
                    ctx.tenant_id,
                    run_id,
                    state=state,
                    assistant_text=result.text,
                    complete=result.complete,
                    model=result.model,
                    provider=result.provider,
                    prompt_tokens=result.usage.prompt_tokens,
                    completion_tokens=result.usage.completion_tokens,
                    cost_estimate_usd=result.cost_estimate_usd,
                    error_code=result.error_code,
                )
            )
            self._usage.record(
                UsageEntry(
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    run_id=run_id,
                    model=result.model,
                    provider=result.provider,
                    prompt_tokens=result.usage.prompt_tokens,
                    completion_tokens=result.usage.completion_tokens,
                    cost_estimate_usd=result.cost_estimate_usd,
                )
            )
        except Exception:
            log.exception("run persistence failed", extra={"run_id": run_id})
            return False
        return True


def _status(result: GenerationResult) -> RunStatus:
    if result.state in {"completed", "error", "cancelled", "blocked"}:
        return result.state
    return "error"
