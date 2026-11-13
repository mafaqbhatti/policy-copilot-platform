"""Agent loop: a persisted state machine around model calls and tool calls.

    running --(model asks for a tool needing approval)--> awaiting_approval --(decision)--> running
    running --(final answer)--> completed        running --(failure / step budget)--> error

The whole working transcript and the not-yet-executed tool calls are saved after every step, so a
run paused for approval survives a restart and is resumed by whichever instance sees the decision.
Calls within one model turn run sequentially, in order; a call that needs approval pauses the run
and the calls after it wait.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from aiplatform.agent.approvals import ApprovalService
from aiplatform.agent.executor import CallOutcome, ToolExecutor
from aiplatform.agent.models import AgentRun, Approval
from aiplatform.agent.store import AgentStore
from aiplatform.agent.stream import error_code_for
from aiplatform.api.context import RequestContext
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import ChatParams, LLMError, Message, ToolCall, ToolSpec
from aiplatform.guardrails.output import OutputContext
from aiplatform.guardrails.service import OUTPUT_BLOCKED_TEXT, GuardrailService
from aiplatform.limits.service import LimitsService
from aiplatform.observability.logging import get_logger
from aiplatform.observability.metrics import Metrics
from aiplatform.observability.tracing import Observability
from aiplatform.observability.usage import UsageEntry, UsageRecorder
from aiplatform.policy.engine import PolicyEngine
from aiplatform.tools.registry import ToolRegistry

log = get_logger("agent")

MAX_CALLS_PER_TURN = 4
STEP_BUDGET_TEXT = "I could not finish this request within the allowed number of steps."
ERROR_TEXT = "I could not complete this request right now."

TurnRecorder = Callable[[RequestContext, str, str, str, str], Awaitable[None]]


class AgentOutcome(BaseModel):
    run: AgentRun
    approval: Approval | None = None


def _ctx_of(run: AgentRun) -> RequestContext:
    return RequestContext(
        tenant_id=run.tenant_id, user_id=run.user_id, roles=run.roles, trace_id=run.trace_id
    )


class AgentRunner:
    def __init__(
        self,
        llm: LLMClient,
        registry: ToolRegistry,
        policy: PolicyEngine,
        store: AgentStore,
        executor: ToolExecutor,
        approvals: ApprovalService,
        usage: UsageRecorder,
        *,
        model: str,
        max_steps: int = 6,
        llm_timeout_s: float = 30.0,
        max_output_tokens: int | None = None,
        limits: LimitsService | None = None,
        record_turn: TurnRecorder | None = None,
        guardrails: GuardrailService | None = None,
        metrics: Metrics | None = None,
        obs: Observability | None = None,
    ) -> None:
        self._obs = obs
        self._metrics = metrics
        self._guardrails = guardrails
        self._llm = llm
        self._registry = registry
        self._policy = policy
        self._store = store
        self._executor = executor
        self._approvals = approvals
        self._usage = usage
        self._model = model
        self._max_steps = max_steps
        self._timeout_s = llm_timeout_s
        self._max_output_tokens = max_output_tokens
        self._limits = limits
        self._record_turn = record_turn

    # ---- entry points ------------------------------------------------------------
    async def start(
        self, ctx: RequestContext, messages: list[Message], user_text: str, conversation_id: str
    ) -> AgentOutcome:
        now = datetime.now(UTC)
        run = AgentRun(
            tenant_id=ctx.tenant_id,
            run_id=_new_id(),
            user_id=ctx.user_id,
            roles=ctx.roles,
            conversation_id=conversation_id,
            trace_id=ctx.trace_id,
            user_text=user_text,
            messages=messages,
            created_at=now,
            updated_at=now,
        )
        await self._store.create_run(run)
        return await self._drive(run)

    async def resume(self, tenant_id: str, run_id: str) -> AgentOutcome:
        """Apply the human decision for the call the run is waiting on, then continue."""
        run = await self._store.get_run(tenant_id, run_id)
        if run is None:
            raise KeyError(run_id)
        if run.state != "awaiting_approval" or not run.pending_calls:
            return AgentOutcome(run=run)
        call = run.pending_calls[0]
        approval = await self._store.get_approval_for_call(tenant_id, run_id, call.id)
        if approval is None:
            return await self._fail(run, "approval_missing")
        content = await self._apply_decision(run, call, approval)
        if content is None:
            return AgentOutcome(run=run, approval=approval)  # still waiting or another worker
        self._push_tool_result(run, call, content)
        run.state = "running"
        await self._store.save_run(run)
        return await self._drive(run)

    async def recover(self, tenant_id: str) -> list[str]:
        """After a restart (or lazily): expire old requests, then resume every run whose
        approval has been decided but not yet applied."""
        await self._approvals.expire_due(tenant_id)
        await self._approvals.mark_stuck_indeterminate(tenant_id)
        resumed: list[str] = []
        for run in await self._store.list_runs_in_state(tenant_id, "awaiting_approval"):
            call = run.pending_calls[0] if run.pending_calls else None
            approval = (
                await self._store.get_approval_for_call(tenant_id, run.run_id, call.id)
                if call
                else None
            )
            if approval is not None and approval.status != "pending":
                await self.resume(tenant_id, run.run_id)
                resumed.append(run.run_id)
        return resumed

    # ---- internals ---------------------------------------------------------------
    async def _apply_decision(self, run: AgentRun, call: ToolCall, a: Approval) -> str | None:
        if a.status == "approved":
            proof = await self._approvals.begin_execution(a)
            if proof is None:
                return None  # lost the race, or stored arguments no longer match their hash
            outcome = await self._executor.execute_approved(run, call, a, proof)
            return outcome.content
        if a.status == "executed" and a.result is not None:  # crashed after the call finished
            if not a.result.get("ok"):
                return self._executor.denied(call.name, "tool_error")
            return str(a.result.get("content", ""))
        reasons = {
            "rejected": "approval_rejected",
            "expired": "approval_expired",
            "indeterminate": "outcome_unknown",
        }
        if a.status in reasons:
            return self._executor.denied(call.name, reasons[a.status])
        return None  # pending / executing

    def _push_tool_result(self, run: AgentRun, call: ToolCall, content: str) -> None:
        run.messages.append(
            Message(role="tool", content=content, tool_call_id=call.id, name=call.name)
        )
        run.pending_calls = [c for c in run.pending_calls if c.id != call.id]

    def _offered_tools(self, run: AgentRun) -> list[ToolSpec]:
        out: list[ToolSpec] = []
        for spec in self._registry.specs(_identity(run)):
            manifest = self._registry.manifest(spec.name)
            if (
                manifest
                and self._policy.decide(
                    run.roles, "tool.invoke", spec.name, risk=manifest.risk
                ).allowed
            ):
                out.append(spec)
        return out

    async def _guard_output(self, ctx: RequestContext, run: AgentRun, text: str) -> str:
        if self._guardrails is None:
            return text
        system = next((m.content for m in run.messages if m.role == "system"), "")
        suite = self._guardrails.output_suite(run.tenant_id, OutputContext(system_text=system))
        verdict = suite.check_final(text)
        if verdict.action != "allow":
            await self._guardrails.record_output(ctx, verdict, run.run_id)
        if verdict.action in ("block", "escalate"):
            return OUTPUT_BLOCKED_TEXT
        if verdict.action == "redact" and verdict.redacted_text is not None:
            return verdict.redacted_text
        return text

    def _llm_span(self) -> AbstractContextManager[Any]:
        if self._obs is None:
            return nullcontext()
        return self._obs.span("agent.llm", {"llm.model": self._model})

    async def _fail(self, run: AgentRun, code: str, text: str = ERROR_TEXT) -> AgentOutcome:
        run.state, run.error_code, run.final_text = "error", code, text
        await self._store.save_run(run)
        return AgentOutcome(run=run)

    async def _process_pending(self, run: AgentRun) -> Approval | None:
        """Run queued tool calls in order. Returns an approval if the run must pause."""
        while run.pending_calls:
            call = run.pending_calls[0]
            outcome: CallOutcome = await self._executor.execute(run, call)
            if outcome.approval is not None:
                run.state = "awaiting_approval"
                await self._store.save_run(run)
                return outcome.approval
            assert outcome.content is not None
            self._push_tool_result(run, call, outcome.content)
            await self._store.save_run(run)
        return None

    async def _drive(self, run: AgentRun) -> AgentOutcome:
        ctx = _ctx_of(run)
        try:
            while True:
                if run.pending_calls:
                    pending = await self._process_pending(run)
                    if pending is not None:
                        return AgentOutcome(run=run, approval=pending)
                if run.steps_used >= self._max_steps:
                    return await self._fail(run, "max_steps_exceeded", STEP_BUDGET_TEXT)
                started = time.monotonic()
                try:
                    with self._llm_span():
                        resp = await self._llm.chat(
                            run.messages,
                            params=ChatParams(
                                model=self._model,
                                max_tokens=self._max_output_tokens,
                                timeout_s=self._timeout_s,
                                request_id=run.trace_id,
                            ),
                            tools=self._offered_tools(run),
                        )
                except LLMError as exc:
                    log.warning("agent model call failed", extra={"run_id": run.run_id})
                    code, message = error_code_for(exc)
                    return await self._fail(run, code, message)
                if self._metrics is not None:
                    self._metrics.generation(
                        model=resp.model,
                        outcome="completed",
                        latency_s=time.monotonic() - started,
                        prompt_tokens=resp.usage.prompt_tokens,
                        completion_tokens=resp.usage.completion_tokens,
                        cost_usd=resp.cost_estimate_usd,
                    )
                run.steps_used += 1
                run.prompt_tokens += resp.usage.prompt_tokens
                run.completion_tokens += resp.usage.completion_tokens
                self._usage.record(
                    UsageEntry(
                        tenant_id=run.tenant_id,
                        user_id=run.user_id,
                        run_id=run.run_id,
                        model=resp.model,
                        provider=resp.provider,
                        prompt_tokens=resp.usage.prompt_tokens,
                        completion_tokens=resp.usage.completion_tokens,
                        cost_estimate_usd=resp.cost_estimate_usd,
                    )
                )
                if self._limits is not None:
                    await self._limits.record(ctx, resp.usage.total_tokens)
                await self._store.add_step(run.tenant_id, run.run_id, "llm", resp.model, "ok")
                run.messages.append(resp.message)
                calls = resp.message.tool_calls
                if not calls:
                    run.state = "completed"
                    run.final_text = await self._guard_output(ctx, run, resp.message.content)
                    await self._store.save_run(run)
                    if self._record_turn is not None:
                        await self._record_turn(
                            ctx, run.conversation_id, run.run_id, run.user_text, run.final_text
                        )
                    return AgentOutcome(run=run)
                run.pending_calls = list(calls[:MAX_CALLS_PER_TURN])
                for extra in calls[MAX_CALLS_PER_TURN:]:  # every call must get an answer
                    run.messages.append(
                        Message(
                            role="tool",
                            content=self._executor.denied(extra.name, "too_many_calls"),
                            tool_call_id=extra.id,
                            name=extra.name,
                        )
                    )
                await self._store.save_run(run)
        except Exception:
            log.exception("agent run crashed", extra={"run_id": run.run_id})
            return await self._fail(run, "internal_error")


def _identity(run: AgentRun) -> Any:
    from aiplatform.agent.executor import identity_of

    return identity_of(run)


def _new_id() -> str:
    import uuid

    return uuid.uuid4().hex
