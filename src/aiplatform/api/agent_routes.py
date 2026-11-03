"""Agent runs and human approvals (layers 06 and 08)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from aiplatform.agent.approvals import ApprovalError
from aiplatform.agent.factory import AgentBundle
from aiplatform.agent.loop import AgentOutcome
from aiplatform.agent.models import Approval
from aiplatform.api.authz import authorize
from aiplatform.api.context import RequestContext, current_context
from aiplatform.api.guard_hooks import gate_input
from aiplatform.api.limits_dep import limited_context
from aiplatform.api.memory_hooks import prepare_memory
from aiplatform.api.rag import RETRIEVAL_DEGRADED_NOTICE, citation_infos, retrieve_degradable
from aiplatform.prompts.composer import build_messages, compose_system_prompt

router = APIRouter(prefix="/v1")


class AgentRunRequest(BaseModel):
    message: str = Field(min_length=1)
    conversation_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")


class ApprovalOut(BaseModel):
    approval_id: str
    run_id: str
    tool: str
    arguments: dict[str, Any]
    args_hash: str
    requested_by: str
    approver_roles: list[str]
    status: str
    expires_at: str
    decided_by: str = ""


class AgentRunOut(BaseModel):
    run_id: str
    conversation_id: str
    state: str
    message: str = ""
    error_code: str = ""
    steps_used: int
    approval: ApprovalOut | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    args_hash: str = Field(min_length=64, max_length=64)
    reason: str = Field(default="", max_length=500)


def _approval_out(a: Approval) -> ApprovalOut:
    return ApprovalOut(
        approval_id=a.approval_id,
        run_id=a.run_id,
        tool=a.tool,
        arguments=a.arguments,
        args_hash=a.args_hash,
        requested_by=a.requested_by,
        approver_roles=a.approver_roles,
        status=a.status,
        expires_at=a.expires_at.isoformat(),
        decided_by=a.decided_by,
    )


def _out(o: AgentOutcome, citations: list[dict[str, Any]] | None = None) -> AgentRunOut:
    pending = o.approval if o.run.state == "awaiting_approval" else None
    return AgentRunOut(
        run_id=o.run.run_id,
        conversation_id=o.run.conversation_id,
        state=o.run.state,
        message=o.run.final_text,
        error_code=o.run.error_code,
        steps_used=o.run.steps_used,
        approval=_approval_out(pending) if pending else None,
        citations=citations or [],
    )


def _bundle(request: Request) -> AgentBundle:
    bundle: AgentBundle | None = getattr(request.app.state, "agent", None)
    if bundle is None:
        raise HTTPException(status_code=404, detail="agent is not enabled")
    return bundle


Ctx = Annotated[RequestContext, Depends(current_context)]
LimitedCtx = Annotated[RequestContext, Depends(limited_context)]


@router.post("/agent/runs", response_model=AgentRunOut)
async def start_run(body: AgentRunRequest, request: Request, ctx: LimitedCtx) -> AgentRunOut:
    state = request.app.state
    bundle = _bundle(request)
    await authorize(state, ctx, "chat")
    if len(body.message) > state.settings.max_input_chars:
        raise HTTPException(status_code=413, detail="message too long")
    composed = compose_system_prompt(
        state.prompt_store,
        state.tenant_configs.get(ctx.tenant_id),
        state.settings.default_prompt_id,
    )
    conversation_id = body.conversation_id or uuid.uuid4().hex
    verdict = await gate_input(state, ctx, body.message)
    if not verdict.allowed:  # no run is created for a refused request
        return AgentRunOut(
            run_id=uuid.uuid4().hex, conversation_id=conversation_id, state="error",
            message=verdict.reply, error_code="guardrail_blocked", steps_used=0,
        )  # fmt: skip
    message = verdict.text
    mem = await prepare_memory(state, ctx, conversation_id, message)
    rag, degraded = await retrieve_degradable(state, ctx, message)
    use_rag = rag is not None and rag.answerable  # tools may answer what documents cannot
    messages = build_messages(
        composed,
        mem.history if mem else [],
        message,
        untrusted=[
            *(mem.untrusted if mem else []),
            *([m.content for m in rag.context_messages] if rag and use_rag else []),
        ],
    )
    with state.obs.span("agent.run"):
        outcome = await bundle.runner.start(ctx, messages, message, conversation_id)
    cites = [c.model_dump() for c in citation_infos(rag)] if use_rag else []
    out = _out(outcome, cites)
    if degraded:
        out.warnings = [RETRIEVAL_DEGRADED_NOTICE]
    return out


@router.get("/agent/runs/{run_id}", response_model=AgentRunOut)
async def get_run(run_id: str, request: Request, ctx: Ctx) -> AgentRunOut:
    bundle = _bundle(request)
    await bundle.runner.recover(ctx.tenant_id)
    run = await bundle.store.get_run(ctx.tenant_id, run_id)
    if run is None or run.user_id != ctx.user_id:
        raise HTTPException(status_code=404, detail="run not found")
    approval = None
    if run.state == "awaiting_approval" and run.pending_calls:
        approval = await bundle.store.get_approval_for_call(
            ctx.tenant_id, run_id, run.pending_calls[0].id
        )
    return _out(AgentOutcome(run=run, approval=approval))


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(request: Request, ctx: Ctx) -> list[ApprovalOut]:
    bundle = _bundle(request)
    await authorize(request.app.state, ctx, "approval.list")
    await bundle.runner.recover(ctx.tenant_id)
    await bundle.approvals.send_reminders(ctx.tenant_id)
    held = bundle.policy.expand_roles(ctx.roles)
    out: list[ApprovalOut] = []
    for a in await bundle.store.list_approvals(ctx.tenant_id, ["pending"]):
        if not (held & set(a.approver_roles)):
            continue
        if a.separation_of_duties and a.requested_by == ctx.user_id:
            continue
        out.append(_approval_out(a))
    return out


@router.post("/approvals/{approval_id}/decision", response_model=AgentRunOut)
async def decide(approval_id: str, body: DecisionIn, request: Request, ctx: Ctx) -> AgentRunOut:
    bundle = _bundle(request)
    obs = request.app.state.obs
    try:
        with obs.span("approval.decide"):
            approval = await bundle.approvals.decide(
                ctx, approval_id, body.decision, body.args_hash, body.reason
            )
    except ApprovalError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    with obs.span("agent.resume"):
        outcome = await bundle.runner.resume(ctx.tenant_id, approval.run_id)
    return _out(outcome)
