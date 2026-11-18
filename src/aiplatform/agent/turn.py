"""One streamed chat turn: run record, generation, persistence, accounting, `done` event.

Persistence runs in `finally`, so the run is recorded even if the client drops mid-stream.
`done` is only emitted after persistence, so `done` implies "the run is stored".
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Protocol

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
from aiplatform.guardrails.base import OutputGuard
from aiplatform.limits.service import LimitsService
from aiplatform.observability.generations import (
    GenerationRecord,
    GenerationRecorder,
    NullGenerationRecorder,
)
from aiplatform.observability.logging import get_logger
from aiplatform.observability.request_metrics import RequestMetricEvent, RequestMetricsWriter
from aiplatform.observability.tracing import Observability, set_attribute
from aiplatform.observability.usage import UsageEntry, UsageRecorder

log = get_logger("turn")


class TurnSink(Protocol):
    """Receives each finished turn (e.g. conversation memory). Failures never fail the turn."""

    async def record(
        self,
        ctx: RequestContext,
        conversation_id: str,
        run_id: str,
        user_text: str,
        assistant_text: str,
    ) -> None: ...


class TurnRunner:
    def __init__(
        self,
        generation: GenerationStream,
        runs: RunStore,
        usage: UsageRecorder,
        obs: Observability,
        generations: GenerationRecorder | None = None,
        sink: TurnSink | None = None,
        limits: LimitsService | None = None,
        request_metrics: RequestMetricsWriter | None = None,
    ) -> None:
        self._sink = sink
        self._limits = limits
        self._request_metrics = request_metrics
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
        user_text: str | None = None,
        guard: OutputGuard | None = None,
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
                    run_id, messages, tools, params, result, emitter=emitter, guard=guard
                ):
                    yield event
            finally:
                persisted = await self._persist(ctx, run_id, result)
                if persisted:
                    await self._sink_turn(ctx, conversation_id, run_id, user_text, result)
                self._record_generation(
                    ctx,
                    run_id,
                    result,
                    prompt_attributes or {},
                    (time.monotonic() - started) * 1000.0,
                    requested_model=params.model,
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
        user_text: str | None = None,
        guardrail_action: str = "allow",
        refusal: bool = False,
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
            if persisted:
                await self._sink_turn(ctx, conversation_id, run_id, user_text, result)
            self._record_generation(
                ctx,
                run_id,
                result,
                prompt_attributes or {},
                (time.monotonic() - started) * 1000.0,
                guardrail_action=guardrail_action,
                refusal=refusal,
            )
            yield DoneEvent(
                run_id=run_id,
                seq=emitter.next_seq(),
                status="completed" if persisted else "error",
                usage=DoneUsage(),
            )

    async def _sink_turn(
        self,
        ctx: RequestContext,
        conversation_id: str,
        run_id: str,
        user_text: str | None,
        result: GenerationResult,
    ) -> None:
        """Record completed turns, and cancelled ones with the partial text the user saw.
        Errors and blocked runs are not added to conversation history."""
        if self._sink is None or user_text is None or not result.text:
            return
        if result.state not in {"completed", "cancelled", "running"}:
            return
        try:
            await asyncio.shield(
                self._sink.record(ctx, conversation_id, run_id, user_text, result.text)
            )
        except Exception:
            log.exception("turn sink failed", extra={"run_id": run_id})

    def _record_generation(
        self,
        ctx: RequestContext,
        run_id: str,
        result: GenerationResult,
        prompt_attributes: dict[str, str],
        latency_ms: float,
        *,
        requested_model: str = "",
        guardrail_action: str = "allow",
        refusal: bool = False,
    ) -> None:
        if result.provider != "none":  # canned replies made no model call
            self._obs.metrics.generation(
                model=result.model,
                outcome="cancelled" if result.state == "running" else result.state,
                latency_s=latency_ms / 1000.0,
                ttft_s=None if result.ttft_ms is None else result.ttft_ms / 1000.0,
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
                cost_usd=result.cost_estimate_usd,
            )
        if self._request_metrics is not None:
            action = guardrail_action
            if result.state == "blocked":
                action = "block"
            elif result.rule_id and action == "allow":
                action = "redact"
            self._request_metrics.enqueue(
                RequestMetricEvent(
                    tenant_id=ctx.tenant_id,
                    route="/v1/chat/stream",
                    status=502 if result.state == "error" else 200,
                    latency_ms=latency_ms,
                    ttft_ms=result.ttft_ms,
                    tokens_in=result.usage.prompt_tokens,
                    tokens_out=result.usage.completion_tokens,
                    cost_estimate_usd=result.cost_estimate_usd,
                    model=result.model,
                    fallback_used=bool(
                        requested_model and result.model and result.model != requested_model
                    ),
                    guardrail_action=action,
                    refusal=refusal,
                    traffic_source="probe" if ctx.is_probe else "visitor",
                )
            )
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
        if self._limits is not None:
            await self._limits.record(ctx, result.usage.total_tokens)
        return True


def _status(result: GenerationResult) -> RunStatus:
    if result.state in {"completed", "error", "cancelled", "blocked"}:
        return result.state
    return "error"
