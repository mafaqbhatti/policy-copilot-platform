"""POST /v1/chat/stream: SSE endpoint with typed events (layer 04)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from aiplatform.agent.turn import TurnRunner
from aiplatform.api.chat import ChatRequest
from aiplatform.api.context import RequestContext, current_context
from aiplatform.api.sse import sse_frames
from aiplatform.gateway import ChatParams
from aiplatform.prompts.composer import build_messages, compose_system_prompt
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import TenantConfigProvider

router = APIRouter(prefix="/v1")


@router.post("/chat/stream")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    ctx: Annotated[RequestContext, Depends(current_context)],
) -> StreamingResponse:
    state = request.app.state
    settings = state.settings
    if len(body.message) > settings.max_input_chars:
        raise HTTPException(status_code=413, detail="message too long")

    store: PromptStore = state.prompt_store
    tenants: TenantConfigProvider = state.tenant_configs
    runner: TurnRunner = state.turn_runner

    composed = compose_system_prompt(store, tenants.get(ctx.tenant_id), settings.default_prompt_id)
    messages = build_messages(composed, [], body.message)
    params = ChatParams(
        model=settings.model_for_tier("standard"),
        timeout_s=settings.llm_timeout_s,
        request_id=ctx.trace_id,
    )
    events = runner.stream(
        ctx,
        body.conversation_id or uuid.uuid4().hex,
        messages,
        None,
        params,
        prompt_attributes=composed.trace_attributes(),
    )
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
