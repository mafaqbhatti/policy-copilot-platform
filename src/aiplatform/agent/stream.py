"""One streamed model generation (layer 04): guardrail modes, retract, failures, cancellation.

`GenerationStream.run` yields typed events (everything except `done`) and fills a mutable
`GenerationResult`. The caller owns persistence and the final `done` event, so persistence also
happens when the consumer is cancelled and the generator cannot yield any more.

Ordering contract for one generation:
    token* [retract] token* tool_call*          (success)
    token* [retract] error                      (failure / interruption)
    token                                       (blocked before anything was sent)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from aiplatform.agent.events import (
    ErrorEvent,
    Event,
    RetractEvent,
    TokenEvent,
    ToolCallEvent,
)
from aiplatform.agent.run_store import RunState
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.pricing import PriceTable
from aiplatform.gateway.types import (
    ChatParams,
    FinishReason,
    LLMBadRequestError,
    LLMChunk,
    LLMError,
    LLMRateLimitError,
    LLMStreamInterrupted,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
    ToolCall,
    ToolSpec,
    Usage,
)
from aiplatform.guardrails.base import OutputGuard, Verdict
from aiplatform.observability.logging import get_logger
from aiplatform.observability.tracing import Observability, set_attribute

log = get_logger("stream")


@dataclass
class GenerationResult:
    state: RunState = "running"
    text: str = ""  # exactly what the client was (or would have been) shown
    complete: bool = False
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: FinishReason | None = None
    provider: str = ""
    model: str = ""
    cost_estimate_usd: float | None = None
    error_code: str | None = None
    rule_id: str | None = None
    ttft_ms: float | None = None


UNAVAILABLE_MESSAGE = (
    "The assistant is temporarily unavailable because no language model could be reached. "
    "Please try again in a few minutes."
)


def error_code_for(exc: LLMError) -> tuple[str, str]:
    """Return (code, client-safe message). Provider text is never forwarded."""
    if isinstance(exc, LLMStreamInterrupted):
        return "stream_interrupted", "The response was interrupted. Please try again."
    if isinstance(exc, LLMUnavailableError):
        return "llm_unavailable", UNAVAILABLE_MESSAGE
    if isinstance(exc, LLMTimeoutError):
        return "upstream_timeout", "The model timed out. Please try again."
    if isinstance(exc, LLMRateLimitError):
        return "upstream_rate_limited", "The model is busy. Please try again shortly."
    if isinstance(exc, LLMBadRequestError):
        return "upstream_rejected", "The model rejected the request."
    return "upstream_unavailable", "The model is temporarily unavailable."


class Emitter:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self._seq = 0

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def token(self, text: str) -> TokenEvent:
        return TokenEvent(run_id=self.run_id, seq=self.next_seq(), text=text)


class GenerationStream:
    def __init__(
        self,
        llm: LLMClient,
        guard: OutputGuard,
        obs: Observability,
        *,
        mode: str,
        holdback_chunks: int,
        retract_message: str,
        price_table: PriceTable | None = None,
    ) -> None:
        if mode not in {"buffered", "sliding_window"}:
            raise ValueError(f"unknown stream mode {mode!r}")
        self._llm = llm
        self._guard = guard
        self._obs = obs
        self._mode = mode
        self._holdback = holdback_chunks
        self._retract_message = retract_message
        self._prices = price_table

    async def run(
        self,
        run_id: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None,
        params: ChatParams,
        result: GenerationResult,
        *,
        emitter: Emitter | None = None,
        guard: OutputGuard | None = None,
    ) -> AsyncIterator[Event]:
        em = emitter or Emitter(run_id)
        active = guard or self._guard
        result.model = params.model
        started = time.monotonic()
        emitted = ""  # text already sent to the client
        held: list[str] = []  # text produced but not yet released
        tool_parts: dict[int, dict[str, Any]] = {}
        upstream: AsyncIterator[LLMChunk] | None = None

        with self._obs.span("llm.stream", {"llm.model": params.model, "run_id": run_id}) as span:
            try:
                try:
                    upstream = await self._llm.chat(messages, tools, stream=True, params=params)
                    async for chunk in upstream:
                        result.provider = chunk.provider
                        result.model = chunk.model
                        if (chunk.delta_text or chunk.tool_call_deltas) and result.ttft_ms is None:
                            result.ttft_ms = (time.monotonic() - started) * 1000.0
                        if chunk.usage is not None:
                            result.usage = chunk.usage
                        if chunk.finish_reason is not None:
                            result.finish_reason = chunk.finish_reason
                        for delta in chunk.tool_call_deltas:
                            part = tool_parts.setdefault(
                                delta.index, {"id": None, "name": None, "args": ""}
                            )
                            part["id"] = delta.id or part["id"]
                            part["name"] = delta.name or part["name"]
                            part["args"] += delta.arguments_fragment
                        if not chunk.delta_text:
                            continue
                        held.append(chunk.delta_text)
                        if self._mode == "buffered":
                            continue
                        verdict = active.check(emitted + "".join(held))
                        if verdict.action in {"block", "escalate"}:
                            async for ev in self._block(em, verdict, emitted, result):
                                yield ev
                            return
                        if verdict.action == "redact":
                            emitted, held, retract = self._apply_redaction(verdict, emitted)
                            if retract is not None:
                                yield RetractEvent(
                                    run_id=run_id,
                                    seq=em.next_seq(),
                                    reason=verdict.rule_id or "redaction",
                                    replacement_text=retract,
                                )
                            result.rule_id = verdict.rule_id
                        while len(held) > self._holdback:
                            piece = held.pop(0)
                            emitted += piece
                            yield em.token(piece)

                    # Stream finished: final full check, then flush what is still held.
                    full = emitted + "".join(held)
                    final_check = getattr(active, "check_final", active.check)
                    verdict = final_check(full)
                    if verdict.action in {"block", "escalate"}:
                        async for ev in self._block(em, verdict, emitted, result):
                            yield ev
                        return
                    if verdict.action == "redact":
                        emitted, held, retract = self._apply_redaction(verdict, emitted)
                        result.rule_id = verdict.rule_id
                        if retract is not None:
                            yield RetractEvent(
                                run_id=run_id,
                                seq=em.next_seq(),
                                reason=verdict.rule_id or "redaction",
                                replacement_text=retract,
                            )
                    for piece in held:
                        emitted += piece
                        yield em.token(piece)
                    held = []
                    result.text = emitted
                    result.complete = True
                    result.state = "completed"

                    calls, bad = self._assemble_tool_calls(tool_parts)
                    if bad:
                        result.state = "error"
                        result.complete = False
                        result.error_code = "invalid_tool_arguments"
                        yield ErrorEvent(
                            run_id=run_id,
                            seq=em.next_seq(),
                            code="invalid_tool_arguments",
                            message="The model produced an invalid tool call.",
                        )
                        return
                    result.tool_calls = calls
                    for call in calls:
                        yield ToolCallEvent(
                            run_id=run_id,
                            seq=em.next_seq(),
                            call_id=call.id,
                            tool=call.name,
                            arguments=call.arguments,
                        )
                except LLMError as exc:
                    code, message = error_code_for(exc)
                    # Never splice another model's text in: only what was already delivered
                    # is kept. Unreleased (held, unchecked) text is dropped.
                    result.text = emitted
                    result.complete = False
                    result.state = "error"
                    result.error_code = code
                    log.warning(
                        "generation failed",
                        extra={"event": "llm_error", "run_id": run_id, "code": code},
                    )
                    yield ErrorEvent(run_id=run_id, seq=em.next_seq(), code=code, message=message)
            except (asyncio.CancelledError, GeneratorExit):
                # Client disconnect / cancellation: stop the upstream call, keep what was sent.
                if result.state == "running":
                    result.state = "cancelled"
                    result.text = emitted
                    result.complete = False
                raise
            except Exception:
                # Unexpected bug: fail closed with a generic error, never leak details.
                log.exception("unexpected generation failure", extra={"run_id": run_id})
                result.state = "error"
                result.text = emitted
                result.complete = False
                result.error_code = "internal_error"
                yield ErrorEvent(
                    run_id=run_id,
                    seq=em.next_seq(),
                    code="internal_error",
                    message="An internal error occurred.",
                )
            finally:
                if upstream is not None:
                    aclose = getattr(upstream, "aclose", None)
                    if aclose is not None:
                        with contextlib.suppress(BaseException):
                            await aclose()
                if self._prices is not None and result.model:
                    result.cost_estimate_usd = self._prices.estimate(result.model, result.usage)
                set_attribute(span, "llm.provider", result.provider)
                set_attribute(span, "llm.state", result.state)
                set_attribute(span, "llm.prompt_tokens", result.usage.prompt_tokens)
                set_attribute(span, "llm.completion_tokens", result.usage.completion_tokens)
                set_attribute(span, "llm.ttft_ms", result.ttft_ms)
                set_attribute(span, "llm.cost_estimate_usd", result.cost_estimate_usd)

    # ---------------------------------------------------------------------
    def _apply_redaction(self, verdict: Verdict, emitted: str) -> tuple[str, list[str], str | None]:
        """Return (emitted, held, retract_replacement). Retract only if sent text must change."""
        new_full = verdict.redacted_text or ""
        if new_full.startswith(emitted):
            return emitted, [new_full[len(emitted) :]], None
        return new_full, [], new_full

    async def _block(
        self, em: Emitter, verdict: Verdict, emitted: str, result: GenerationResult
    ) -> AsyncIterator[Event]:
        result.state = "blocked"
        result.rule_id = verdict.rule_id
        result.text = self._retract_message  # never persist the violating text
        result.complete = True
        log.warning(
            "output blocked",
            extra={"event": "output_blocked", "run_id": em.run_id, "rule_id": verdict.rule_id},
        )
        if emitted:
            yield RetractEvent(
                run_id=em.run_id,
                seq=em.next_seq(),
                reason=verdict.rule_id or "policy",
                replacement_text=self._retract_message,
            )
        else:
            yield em.token(self._retract_message)

    @staticmethod
    def _assemble_tool_calls(parts: dict[int, dict[str, Any]]) -> tuple[list[ToolCall], bool]:
        calls: list[ToolCall] = []
        for index in sorted(parts):
            part = parts[index]
            if not part["name"]:
                return [], True
            raw = part["args"] or "{}"
            try:
                args = json.loads(raw)
            except json.JSONDecodeError:
                return [], True
            if not isinstance(args, dict):
                return [], True
            calls.append(
                ToolCall(id=part["id"] or f"call-{index}", name=part["name"], arguments=args)
            )
        return calls, False
