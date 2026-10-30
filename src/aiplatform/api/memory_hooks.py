"""Glue between the chat routes and the memory service (no-ops when memory is not configured)."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from aiplatform.api.context import RequestContext
from aiplatform.memory.conversations import ConversationAccessError
from aiplatform.memory.service import MemoryContext, MemoryService
from aiplatform.observability.logging import get_logger

log = get_logger("api.memory")


async def prepare_memory(
    state: Any, ctx: RequestContext, conversation_id: str, query: str
) -> MemoryContext | None:
    memory: MemoryService | None = getattr(state, "memory", None)
    if memory is None:
        return None
    try:
        return await memory.prepare(ctx, conversation_id, query)
    except ConversationAccessError as exc:
        # Same answer for "does not exist" and "belongs to someone else".
        raise HTTPException(status_code=404, detail="conversation not found") from exc


async def record_turn(
    state: Any,
    ctx: RequestContext,
    conversation_id: str,
    run_id: str,
    user_text: str,
    assistant_text: str,
) -> None:
    memory: MemoryService | None = getattr(state, "memory", None)
    if memory is None:
        return
    try:
        await memory.record(ctx, conversation_id, run_id, user_text, assistant_text)
    except Exception:  # the answer was already produced; losing history must not fail the request
        log.exception("recording turn failed", extra={"run_id": run_id})
