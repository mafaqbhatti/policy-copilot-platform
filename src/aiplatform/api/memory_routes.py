"""User-facing memory controls: list, add, edit, hard-delete facts; delete a conversation.

Everything is scoped to the authenticated tenant and user. Tenant-wide facts are visible here but
read-only; writing them needs the admin API (Milestone 7, behind the policy engine in Milestone 4).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from aiplatform.api.authz import authorize
from aiplatform.api.context import RequestContext, current_context
from aiplatform.memory.facts import MAX_FACT_CHARS, FactNotFound, MemoryFact
from aiplatform.memory.service import MemoryService

router = APIRouter(prefix="/v1")


class FactIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_FACT_CHARS)


class FactOut(BaseModel):
    fact_id: str
    scope: str
    text: str
    source: str
    source_conversation_id: str
    created_at: str
    updated_at: str
    expires_at: str | None
    editable: bool


def _out(f: MemoryFact) -> FactOut:
    return FactOut(
        fact_id=f.fact_id,
        scope=f.scope,
        text=f.text,
        source=f.source,
        source_conversation_id=f.source_conversation_id,
        created_at=f.created_at.isoformat(),
        updated_at=f.updated_at.isoformat(),
        expires_at=f.expires_at.isoformat() if f.expires_at else None,
        editable=f.scope == "user",
    )


async def _authz(request: Request, ctx: RequestContext, action: str) -> None:
    await authorize(request.app.state, ctx, action)


def _memory(request: Request) -> MemoryService:
    memory: MemoryService | None = getattr(request.app.state, "memory", None)
    if memory is None:
        raise HTTPException(status_code=404, detail="memory is not enabled")
    return memory


Ctx = Annotated[RequestContext, Depends(current_context)]


def _check(memory: MemoryService, text: str) -> None:
    rule = memory.guard.check(text)
    if rule is not None:
        raise HTTPException(status_code=422, detail=f"this text cannot be stored ({rule})")


@router.get("/memory", response_model=list[FactOut])
async def list_facts(request: Request, ctx: Ctx) -> list[FactOut]:
    await _authz(request, ctx, "memory.read")
    memory = _memory(request)
    return [_out(f) for f in await memory.facts.list_visible(ctx.tenant_id, ctx.user_id)]


@router.post("/memory", response_model=FactOut, status_code=201)
async def add_fact(body: FactIn, request: Request, ctx: Ctx) -> FactOut:
    await _authz(request, ctx, "memory.write")
    memory = _memory(request)
    _check(memory, body.text)
    fact = await memory.facts.add(ctx.tenant_id, ctx.user_id, body.text, source="user")
    if fact is None:
        raise HTTPException(status_code=409, detail="already stored")
    return _out(fact)


@router.patch("/memory/{fact_id}", response_model=FactOut)
async def edit_fact(fact_id: str, body: FactIn, request: Request, ctx: Ctx) -> FactOut:
    await _authz(request, ctx, "memory.write")
    memory = _memory(request)
    _check(memory, body.text)
    try:
        return _out(await memory.facts.edit(ctx.tenant_id, ctx.user_id, fact_id, body.text))
    except FactNotFound as exc:
        raise HTTPException(status_code=404, detail="fact not found") from exc


@router.delete("/memory/{fact_id}", status_code=204)
async def delete_fact(fact_id: str, request: Request, ctx: Ctx) -> Response:
    await _authz(request, ctx, "memory.write")
    memory = _memory(request)
    try:
        await memory.facts.delete(ctx.tenant_id, ctx.user_id, fact_id)
    except FactNotFound as exc:
        raise HTTPException(status_code=404, detail="fact not found") from exc
    return Response(status_code=204)


@router.delete("/memory")
async def delete_all_facts(request: Request, ctx: Ctx) -> dict[str, Any]:
    await _authz(request, ctx, "memory.write")
    memory = _memory(request)
    return {"deleted": await memory.facts.delete_all_for_user(ctx.tenant_id, ctx.user_id)}


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str, request: Request, ctx: Ctx) -> Response:
    await _authz(request, ctx, "memory.write")
    memory = _memory(request)
    if not await memory.conversations.delete_conversation(
        ctx.tenant_id, ctx.user_id, conversation_id
    ):
        raise HTTPException(status_code=404, detail="conversation not found")
    return Response(status_code=204)
