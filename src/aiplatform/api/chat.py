"""Non-streaming chat endpoint (layers 01 + 02). Streaming arrives in Milestone 1."""

from __future__ import annotations

import time
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from aiplatform.agent.events import CitationInfo
from aiplatform.agent.stream import UNAVAILABLE_MESSAGE
from aiplatform.api.authz import authorize
from aiplatform.api.cache_hooks import open_session
from aiplatform.api.context import RequestContext
from aiplatform.api.guard_hooks import gate_input, guard_final_text, output_guard_for
from aiplatform.api.limits_dep import limited_context
from aiplatform.api.memory_hooks import prepare_memory, record_turn
from aiplatform.api.rag import RETRIEVAL_DEGRADED_NOTICE, citation_infos, retrieve_degradable
from aiplatform.api.route_hooks import RouteOut, decide_route, route_out
from aiplatform.gateway import ChatParams
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import (
    LLMBadRequestError,
    LLMError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from aiplatform.observability.request_metrics import RequestMetricEvent, RequestMetricsWriter
from aiplatform.observability.usage import UsageEntry
from aiplatform.prompts.composer import build_messages, compose_system_prompt
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import TenantConfigProvider
from aiplatform.retrieval.answer import NO_ANSWER_TEXT, validate_citations

router = APIRouter(prefix="/v1")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    conversation_id: str | None = Field(default=None, max_length=64)


class UsageOut(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class PromptOut(BaseModel):
    ids: str
    versions: str
    hash: str


class ChatResponse(BaseModel):
    run_id: str
    conversation_id: str
    message: str
    provider: str
    model: str
    finish_reason: str
    usage: UsageOut
    cost_estimate_usd: float | None
    cost_is_estimate: bool = True
    prompt: PromptOut
    citations: list[CitationInfo] = Field(default_factory=list)
    invalid_citations: list[int] = Field(default_factory=list)
    retrieval_id: str | None = None
    route: RouteOut | None = None
    cache: str | None = None  # "exact" or "semantic" when served from the cache
    warnings: list[str] = Field(default_factory=list)  # e.g. document search was unavailable


def _http_error(exc: LLMError) -> HTTPException:
    """Map normalized gateway errors to generic client-safe responses (no provider text)."""
    if isinstance(exc, LLMUnavailableError):
        wait = exc.retry_after_s
        headers = {"Retry-After": str(max(1, int(wait)))} if wait else None
        return HTTPException(status_code=503, detail=UNAVAILABLE_MESSAGE, headers=headers)
    if isinstance(exc, LLMTimeoutError):
        return HTTPException(status_code=504, detail="The model timed out. Please try again.")
    if isinstance(exc, LLMRateLimitError):
        return HTTPException(status_code=503, detail="The model is busy. Please try again shortly.")
    if isinstance(exc, LLMBadRequestError):
        return HTTPException(status_code=502, detail="The model rejected the request.")
    return HTTPException(status_code=502, detail="The model is temporarily unavailable.")


@router.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    request: Request,
    ctx: Annotated[RequestContext, Depends(limited_context)],
) -> ChatResponse:
    state = request.app.state
    settings = state.settings
    started = time.monotonic()
    await authorize(state, ctx, "chat")
    if len(body.message) > settings.max_input_chars:
        raise HTTPException(status_code=413, detail="message too long")

    llm: LLMClient = state.llm
    store: PromptStore = state.prompt_store
    tenants: TenantConfigProvider = state.tenant_configs
    rm: RequestMetricsWriter | None = getattr(state, "request_metrics", None)
    traffic: Literal["visitor", "probe"] = "probe" if ctx.is_probe else "visitor"

    composed = compose_system_prompt(store, tenants.get(ctx.tenant_id), settings.default_prompt_id)
    conversation_id = body.conversation_id or uuid.uuid4().hex
    obs = state.obs
    with obs.span("guardrail.input"):
        verdict = await gate_input(state, ctx, body.message)
    if not verdict.allowed:  # refused before anything reads memory or documents
        if rm is not None:
            rm.enqueue(
                RequestMetricEvent(
                    tenant_id=ctx.tenant_id,
                    route="/v1/chat",
                    status=200,
                    latency_ms=(time.monotonic() - started) * 1000.0,
                    guardrail_action=verdict.action,
                    traffic_source=traffic,
                )
            )
        return _canned_response(
            state, ctx, body, conversation_id, composed.trace_attributes(), None,
            text=verdict.reply, finish_reason="guardrail",
        )  # fmt: skip
    message = verdict.text
    with obs.span("memory.prepare"):
        mem = await prepare_memory(state, ctx, conversation_id, message)
    history = mem.history if mem else []
    with obs.span("router.decide"):
        decision = decide_route(state, message, history_messages=len(history))
    smalltalk = decision is not None and decision.intent == "smalltalk"
    rag, degraded = (
        (None, False) if smalltalk else await retrieve_degradable(state, ctx, message)
    )  # no "don't know" for hello
    if rag is not None and not rag.answerable:
        canned = _canned_response(
            state, ctx, body, conversation_id, composed.trace_attributes(), rag.retrieval_id,
            route=route_out(decision),
        )  # fmt: skip
        await record_turn(state, ctx, conversation_id, canned.run_id, message, canned.message)
        if rm is not None:
            rm.enqueue(
                RequestMetricEvent(
                    tenant_id=ctx.tenant_id,
                    route="/v1/chat",
                    status=200,
                    latency_ms=(time.monotonic() - started) * 1000.0,
                    refusal=True,
                    traffic_source=traffic,
                )
            )
        return canned
    messages = build_messages(
        composed,
        mem.history if mem else [],
        message,
        untrusted=[
            *(mem.untrusted if mem else []),
            *([m.content for m in rag.context_messages] if rag else []),
        ],
    )
    params = ChatParams(
        model=decision.model if decision else settings.model_for_tier("standard"),
        max_tokens=settings.max_output_tokens,
        timeout_s=settings.llm_timeout_s,
        request_id=ctx.trace_id,
    )
    session = None if degraded else open_session(  # never cache an answer made without documents
        state, ctx, messages=messages, params=params, prompt_hash=composed.content_hash, rag=rag,
        memory_used=bool(mem and mem.untrusted), history_messages=len(history), query=message,
    )  # fmt: skip
    with obs.span("cache.lookup"):
        resp = await session.lookup(ctx.trace_id or "") if session else None
    if resp is None:
        with obs.span("llm.chat", {"llm.model": params.model}):
            try:
                resp = await llm.chat(messages, params=params)
            except LLMError as exc:
                http_err = _http_error(exc)
                if rm is not None:
                    rm.enqueue(
                        RequestMetricEvent(
                            tenant_id=ctx.tenant_id,
                            route="/v1/chat",
                            status=http_err.status_code,
                            latency_ms=(time.monotonic() - started) * 1000.0,
                            model=params.model,
                            traffic_source=traffic,
                        )
                    )
                raise http_err from exc

    if resp.provider != "cache":
        state.obs.metrics.generation(
            model=resp.model,
            outcome="completed",
            latency_s=resp.latency_ms / 1000.0,
            prompt_tokens=resp.usage.prompt_tokens,
            completion_tokens=resp.usage.completion_tokens,
            cost_usd=resp.cost_estimate_usd,
        )
    attrs = composed.trace_attributes()
    run_id = uuid.uuid4().hex
    guard = output_guard_for(state, ctx, composed.text, rag)
    with obs.span("guardrail.output"):
        reply = await guard_final_text(state, ctx, guard, resp.message.content, run_id)
    shown = f"{RETRIEVAL_DEGRADED_NOTICE}\n\n{reply}" if degraded else reply
    if session is not None and session.kind is None and reply == resp.message.content:
        if resp.finish_reason == "stop":  # only complete, unmodified, guard-approved answers
            await session.store(resp)
    invalid: list[int] = []
    if rag is not None:
        # reported as the model wrote it; the shown reply has invalid markers removed
        invalid = validate_citations(resp.message.content, rag.citations).invalid
    state.usage.record(
        UsageEntry(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            run_id=run_id,
            model=resp.model,
            provider=resp.provider,
            prompt_tokens=resp.usage.prompt_tokens,
            completion_tokens=resp.usage.completion_tokens,
            cost_estimate_usd=resp.cost_estimate_usd,
        )
    )
    if state.limits is not None:
        await state.limits.record(ctx, resp.usage.total_tokens)
    await record_turn(state, ctx, conversation_id, run_id, message, reply)
    if rm is not None:
        out_action = verdict.action
        if reply != resp.message.content:
            out_action = "redact" if resp.message.content else "block"
        rm.enqueue(
            RequestMetricEvent(
                tenant_id=ctx.tenant_id,
                route="/v1/chat",
                status=200,
                latency_ms=(time.monotonic() - started) * 1000.0,
                tokens_in=resp.usage.prompt_tokens,
                tokens_out=resp.usage.completion_tokens,
                cost_estimate_usd=resp.cost_estimate_usd,
                cache_hit=bool(session and session.kind),
                model=resp.model,
                fallback_used=bool(
                    resp.provider != "cache" and resp.model and resp.model != params.model
                ),
                guardrail_action=out_action,
                refusal=reply.strip() == NO_ANSWER_TEXT,
                traffic_source=traffic,
            )
        )
    return ChatResponse(
        run_id=run_id,
        conversation_id=conversation_id,
        message=shown,
        provider=resp.provider,
        model=resp.model,
        finish_reason=resp.finish_reason,
        usage=UsageOut(
            prompt_tokens=resp.usage.prompt_tokens,
            completion_tokens=resp.usage.completion_tokens,
            total_tokens=resp.usage.total_tokens,
        ),
        cost_estimate_usd=resp.cost_estimate_usd,
        prompt=PromptOut(
            ids=attrs["prompt.ids"], versions=attrs["prompt.versions"], hash=attrs["prompt.hash"]
        ),
        route=route_out(decision),
        cache=session.kind if session else None,
        citations=citation_infos(rag),
        invalid_citations=invalid,
        retrieval_id=rag.retrieval_id if rag else None,
        warnings=[RETRIEVAL_DEGRADED_NOTICE] if degraded else [],
    )


def _canned_response(
    state: Any,
    ctx: RequestContext,
    body: ChatRequest,
    conversation_id: str,
    attrs: dict[str, str],
    retrieval_id: str | None,
    *,
    text: str = NO_ANSWER_TEXT,
    finish_reason: str = "stop",
    route: RouteOut | None = None,
) -> ChatResponse:
    """A fixed reply with no model call: no relevant documents, or refused by a guardrail."""
    run_id = uuid.uuid4().hex
    state.usage.record(
        UsageEntry(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            run_id=run_id,
            model="",
            provider="none",
            prompt_tokens=0,
            completion_tokens=0,
            cost_estimate_usd=None,
        )
    )
    return ChatResponse(
        run_id=run_id,
        conversation_id=conversation_id,
        message=text,
        provider="none",
        model="",
        finish_reason=finish_reason,
        usage=UsageOut(prompt_tokens=0, completion_tokens=0, total_tokens=0),
        cost_estimate_usd=None,
        prompt=PromptOut(
            ids=attrs["prompt.ids"], versions=attrs["prompt.versions"], hash=attrs["prompt.hash"]
        ),
        retrieval_id=retrieval_id,
        route=route,
    )
