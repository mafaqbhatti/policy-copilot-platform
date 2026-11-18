"""POST /v1/chat/stream: SSE endpoint with typed events (layer 04)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from aiplatform.agent.events import Event, WarningEvent
from aiplatform.agent.turn import TurnRunner
from aiplatform.api.authz import authorize
from aiplatform.api.chat import ChatRequest
from aiplatform.api.context import RequestContext
from aiplatform.api.guard_hooks import gate_input, output_guard_for
from aiplatform.api.limits_dep import limited_context
from aiplatform.api.memory_hooks import prepare_memory
from aiplatform.api.rag import RETRIEVAL_DEGRADED_NOTICE, citation_infos, retrieve_degradable
from aiplatform.api.route_hooks import decide_route
from aiplatform.api.sse import sse_frames
from aiplatform.gateway import ChatParams
from aiplatform.prompts.composer import build_messages, compose_system_prompt
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import TenantConfigProvider
from aiplatform.retrieval.answer import NO_ANSWER_TEXT

router = APIRouter(prefix="/v1")


@router.post("/chat/stream")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    ctx: Annotated[RequestContext, Depends(limited_context)],
) -> StreamingResponse:
    state = request.app.state
    settings = state.settings
    await authorize(state, ctx, "chat")
    if len(body.message) > settings.max_input_chars:
        raise HTTPException(status_code=413, detail="message too long")

    store: PromptStore = state.prompt_store
    tenants: TenantConfigProvider = state.tenant_configs
    runner: TurnRunner = state.turn_runner

    composed = compose_system_prompt(store, tenants.get(ctx.tenant_id), settings.default_prompt_id)
    conversation_id = body.conversation_id or uuid.uuid4().hex
    verdict = await gate_input(state, ctx, body.message)
    if not verdict.allowed:
        refused = runner.canned(
            ctx,
            conversation_id,
            verdict.reply,
            prompt_attributes=composed.trace_attributes(),
            guardrail_action=verdict.action,
        )
        return _response(refused, settings)
    message = verdict.text
    mem = await prepare_memory(state, ctx, conversation_id, message)
    decision = decide_route(state, message, history_messages=len(mem.history) if mem else 0)
    smalltalk = decision is not None and decision.intent == "smalltalk"
    rag, degraded = (None, False) if smalltalk else await retrieve_degradable(state, ctx, message)
    if rag is not None and not rag.answerable:
        canned = runner.canned(
            ctx,
            conversation_id,
            NO_ANSWER_TEXT,
            prompt_attributes=composed.trace_attributes(),
            user_text=message,
            refusal=True,
        )
        return _response(canned, settings)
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
    events = runner.stream(
        ctx,
        conversation_id,
        messages,
        None,
        params,
        prompt_attributes={
            **composed.trace_attributes(),
            **(decision.trace_attributes() if decision else {}),
        },
        citations=citation_infos(rag),
        user_text=message,
        guard=output_guard_for(state, ctx, composed.text, rag),
    )
    if degraded:
        events = _with_warning(events)
    return _response(events, settings)


async def _with_warning(events: AsyncIterator[Event]) -> AsyncIterator[Event]:
    """Disclose degraded retrieval before the first token (seq 0 is reserved for this)."""
    first = True
    async for event in events:
        if first:
            first = False
            yield WarningEvent(
                run_id=event.run_id,
                seq=0,
                code="retrieval_unavailable",
                message=RETRIEVAL_DEGRADED_NOTICE,
            )
        yield event


def _response(events: AsyncIterator[Event], settings: Any) -> StreamingResponse:
    return StreamingResponse(
        sse_frames(
            events,
            heartbeat_s=settings.sse_heartbeat_s,
            queue_size=settings.sse_queue_size,
            write_timeout_s=settings.client_write_timeout_s,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
