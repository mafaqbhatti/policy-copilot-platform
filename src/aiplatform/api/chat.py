"""Non-streaming chat endpoint (layers 01 + 02). Streaming arrives in Milestone 1."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from aiplatform.api.context import RequestContext, current_context
from aiplatform.gateway import ChatParams
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import (
    LLMBadRequestError,
    LLMError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from aiplatform.observability.usage import UsageEntry
from aiplatform.prompts.composer import build_messages, compose_system_prompt
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import TenantConfigProvider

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


def _http_error(exc: LLMError) -> HTTPException:
    """Map normalized gateway errors to generic client-safe responses (no provider text)."""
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
    ctx: Annotated[RequestContext, Depends(current_context)],
) -> ChatResponse:
    state = request.app.state
    settings = state.settings
    if len(body.message) > settings.max_input_chars:
        raise HTTPException(status_code=413, detail="message too long")

    llm: LLMClient = state.llm
    store: PromptStore = state.prompt_store
    tenants: TenantConfigProvider = state.tenant_configs

    composed = compose_system_prompt(store, tenants.get(ctx.tenant_id), settings.default_prompt_id)
    messages = build_messages(composed, [], body.message)
    params = ChatParams(
        model=settings.model_for_tier("standard"),
        timeout_s=settings.llm_timeout_s,
        request_id=ctx.trace_id,
    )
    try:
        resp = await llm.chat(messages, params=params)
    except LLMError as exc:
        raise _http_error(exc) from exc

    attrs = composed.trace_attributes()
    run_id = uuid.uuid4().hex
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
    return ChatResponse(
        run_id=run_id,
        conversation_id=body.conversation_id or uuid.uuid4().hex,
        message=resp.message.content,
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
    )
