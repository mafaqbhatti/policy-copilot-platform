"""Executes ONE model-requested tool call under policy: decide -> (approval) -> run -> audit.

Fail-closed rules: an audit write that fails aborts the call (nothing runs unrecorded); an
unknown tool, a policy denial, invalid arguments and an unavailable approval path all return an
error result to the model instead of executing.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any

from aiplatform.agent.approvals import ApprovalService
from aiplatform.agent.models import AgentRun, Approval
from aiplatform.agent.store import AgentStore
from aiplatform.api.context import RequestContext
from aiplatform.gateway.types import ToolCall
from aiplatform.guardrails.service import GuardrailService
from aiplatform.observability.metrics import Metrics
from aiplatform.observability.tracing import Observability
from aiplatform.policy.audit import AuditLog
from aiplatform.policy.engine import PolicyEngine
from aiplatform.tools.registry import ToolRegistry, wrap_tool_result
from aiplatform.tools.types import (
    ApprovalProof,
    ToolIdentity,
    ToolResult,
    canonical_args_hash,
)


@dataclass
class CallOutcome:
    content: str | None = None  # tool message content when the call finished
    approval: Approval | None = None  # set when the run must wait for a human


def context_of(run: AgentRun) -> RequestContext:
    return RequestContext(
        tenant_id=run.tenant_id, user_id=run.user_id, roles=run.roles, trace_id=run.trace_id
    )


def identity_of(run: AgentRun) -> ToolIdentity:
    return ToolIdentity(tenant_id=run.tenant_id, user_id=run.user_id, roles=run.roles)


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        policy: PolicyEngine,
        audit: AuditLog,
        approvals: ApprovalService,
        store: AgentStore,
        guardrails: GuardrailService | None = None,
        metrics: Metrics | None = None,
        obs: Observability | None = None,
    ) -> None:
        self._obs = obs
        self._metrics = metrics
        self._guardrails = guardrails
        self._registry = registry
        self._policy = policy
        self._audit = audit
        self._approvals = approvals
        self._store = store

    @staticmethod
    def denied(name: str, code: str) -> str:
        return wrap_tool_result(ToolResult(ok=False, tool=name, error_code=code))

    async def _audit_call(
        self, run: AgentRun, call: ToolCall, decision: str, rule_id: str = "", **detail: object
    ) -> None:
        await self._audit.append(
            tenant_id=run.tenant_id,
            actor_id=run.user_id,
            actor_roles=run.roles,
            action="tool.invoke",
            resource=call.name,
            decision=decision,
            rule_id=rule_id,
            run_id=run.run_id,
            trace_id=run.trace_id,
            args_hash=canonical_args_hash(call.name, call.arguments, run.tenant_id, run.user_id),
            detail=dict(detail),
        )

    async def execute(self, run: AgentRun, call: ToolCall) -> CallOutcome:
        manifest = self._registry.manifest(call.name)
        if manifest is None:
            await self._audit_call(run, call, "deny", reason="unknown_tool")
            return CallOutcome(content=self.denied(call.name, "unknown_tool"))
        decision = self._policy.decide(run.roles, "tool.invoke", call.name, risk=manifest.risk)
        if not decision.allowed:
            await self._audit_call(run, call, "deny", decision.rule_id, reason=decision.reason)
            await self._store.add_step(run.tenant_id, run.run_id, "tool", call.name, "denied")
            return CallOutcome(content=self.denied(call.name, "forbidden_role"))
        if not self._registry.check_arguments(call.name, call.arguments):
            await self._audit_call(run, call, "invalid_arguments", decision.rule_id)
            return CallOutcome(content=self.denied(call.name, "invalid_arguments"))
        if self._guardrails is not None:
            guard = await self._guardrails.check_tool_args(
                context_of(run), call.name, call.arguments, run.run_id
            )
            if guard.action == "block":
                await self._audit_call(
                    run, call, "deny", f"guard.{guard.rule_id}", reason="guardrail"
                )
                return CallOutcome(content=self.denied(call.name, "guardrail_blocked"))
        if decision.requires_approval:
            assert decision.approval is not None
            approval = await self._approvals.request(
                tenant_id=run.tenant_id,
                run_id=run.run_id,
                user_id=run.user_id,
                tool_call_id=call.id,
                tool=call.name,
                arguments=call.arguments,
                spec=decision.approval,
                trace_id=run.trace_id,
                roles=run.roles,
            )
            await self._audit_call(
                run, call, "approval_required", decision.rule_id, approval_id=approval.approval_id
            )
            await self._store.add_step(
                run.tenant_id,
                run.run_id,
                "approval",
                call.name,
                "pending",
                args_hash=approval.args_hash,
            )
            return CallOutcome(approval=approval)
        await self._audit_call(run, call, "allow", decision.rule_id)
        with self._span("tool.invoke", call.name):
            result = await self._registry.invoke(identity_of(run), call.name, call.arguments)
        return await self._finish(run, call, result)

    def _span(self, name: str, tool: str) -> AbstractContextManager[Any]:
        if self._obs is None:
            return nullcontext()
        return self._obs.span(name, {"tool": tool})

    async def execute_approved(
        self, run: AgentRun, call: ToolCall, approval: Approval, proof: ApprovalProof
    ) -> CallOutcome:
        await self._audit_call(
            run,
            call,
            "allow_approved",
            approval_id=approval.approval_id,
            approved_by=approval.decided_by,
        )
        with self._span("tool.invoke", call.name):
            result = await self._registry.invoke(
                identity_of(run), call.name, call.arguments, approval=proof
            )
        await self._approvals.finish_execution(
            approval, {"ok": result.ok, "error_code": result.error_code, "content": result.content}
        )
        return await self._finish(run, call, result)

    async def _finish(self, run: AgentRun, call: ToolCall, result: ToolResult) -> CallOutcome:
        if self._guardrails is not None and result.ok:
            scan = self._guardrails.scan_untrusted(run.tenant_id, result.content)
            if scan.action == "block":  # indirect injection in tool output: the model never sees it
                await self._guardrails.record_context(
                    context_of(run), scan, f"tool:{call.name}", run.run_id
                )
                result = result.model_copy(
                    update={"content": "[content withheld: flagged by a safety check]"}
                )
        if self._metrics is not None:
            self._metrics.tool_call(call.name, result.ok)
        await self._audit_call(
            run,
            call,
            "ok" if result.ok else "error",
            reason=result.error_code or "",
            truncated=result.truncated,
        )
        await self._store.add_step(
            run.tenant_id,
            run.run_id,
            "tool",
            call.name,
            "ok" if result.ok else "error",
            args_hash=canonical_args_hash(call.name, call.arguments, run.tenant_id, run.user_id),
        )
        return CallOutcome(content=wrap_tool_result(result))
