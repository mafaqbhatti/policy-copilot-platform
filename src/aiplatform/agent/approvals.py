"""Human approval gate (layer 08).

Lifecycle of one approval (every arrow is a compare-and-swap, so races have one winner):

    pending --approve--> approved --start--> executing --done--> executed
       |                                         |
       |--reject--> rejected                     `--crash--> indeterminate (never re-run)
       `--ttl-----> expired

Safety properties, each covered by a test:
- bound to a hash of the exact tool, arguments, tenant and requester; the approver must echo the
  hash they reviewed, and the stored arguments are re-hashed before execution (tamper check);
- the approver needs a role listed by the policy and may not be the requester (separation
  of duties);
- decisions after expiry are refused; expired approvals never execute;
- a tool is executed at most once: `executing` is entered before the call and a crash leaves
  `indeterminate` for a human to inspect rather than silently repeating a destructive action.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx

from aiplatform.agent.models import Approval
from aiplatform.agent.store import AgentStore
from aiplatform.api.context import RequestContext
from aiplatform.observability.logging import get_logger
from aiplatform.observability.metrics import Metrics
from aiplatform.policy.audit import AuditLog
from aiplatform.policy.engine import ApprovalSpec, PolicyEngine
from aiplatform.tools.types import ApprovalProof, canonical_args_hash

log = get_logger("approvals")


class ApprovalError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class Notifier(Protocol):
    async def approval_requested(self, approval: Approval) -> None: ...

    async def approval_reminder(self, approval: Approval) -> None: ...


class LogNotifier:
    """Dev notifier: writes a log line (no arguments, they may contain personal data)."""

    async def approval_requested(self, approval: Approval) -> None:
        log.info(
            "approval requested",
            extra={
                "approval_id": approval.approval_id,
                "tool": approval.tool,
                "tenant_id": approval.tenant_id,
            },
        )

    async def approval_reminder(self, approval: Approval) -> None:
        log.info(
            "approval reminder",
            extra={
                "approval_id": approval.approval_id,
                "tool": approval.tool,
                "tenant_id": approval.tenant_id,
            },
        )


class WebhookNotifier:
    """POSTs a small JSON event to a configured URL (chat or ticketing integrations can relay it).
    Arguments are NOT included. Delivery failures are logged and never block the run.
    UNVERIFIED against a real receiver; tested with a mock transport only."""

    def __init__(self, url: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._url = url
        self._client = client

    async def _post(self, kind: str, a: Approval) -> None:
        body = {
            "event": kind,
            "approval_id": a.approval_id,
            "tenant_id": a.tenant_id,
            "tool": a.tool,
            "requested_by": a.requested_by,
            "approver_roles": a.approver_roles,
            "expires_at": a.expires_at.isoformat(),
        }
        try:
            client = self._client or httpx.AsyncClient(timeout=5.0)
            try:
                resp = await client.post(self._url, json=body)
                resp.raise_for_status()
            finally:
                if self._client is None:
                    await client.aclose()
        except Exception as exc:
            log.warning("approval webhook failed", extra={"error": type(exc).__name__})

    async def approval_requested(self, approval: Approval) -> None:
        await self._post("approval.requested", approval)

    async def approval_reminder(self, approval: Approval) -> None:
        await self._post("approval.reminder", approval)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ApprovalService:
    def __init__(
        self,
        store: AgentStore,
        policy: PolicyEngine,
        audit: AuditLog,
        notifier: Notifier,
        *,
        reminder_after_s: float = 900,
        indeterminate_after_s: float = 300,
        clock: Callable[[], datetime] = _utcnow,
        metrics: Metrics | None = None,
    ) -> None:
        self._metrics = metrics
        self._store = store
        self._policy = policy
        self._audit = audit
        self._notifier = notifier
        self._reminder_after = timedelta(seconds=reminder_after_s)
        self._stuck_after = timedelta(seconds=indeterminate_after_s)
        self._clock = clock

    # ---- request -----------------------------------------------------------------
    async def request(
        self,
        *,
        tenant_id: str,
        run_id: str,
        user_id: str,
        tool_call_id: str,
        tool: str,
        arguments: dict[str, Any],
        spec: ApprovalSpec,
        trace_id: str = "",
        roles: frozenset[str] = frozenset(),
    ) -> Approval:
        now = self._clock()
        approval = Approval(
            tenant_id=tenant_id,
            approval_id=uuid.uuid4().hex,
            run_id=run_id,
            tool_call_id=tool_call_id,
            tool=tool,
            arguments=arguments,
            args_hash=canonical_args_hash(tool, arguments, tenant_id, user_id),
            requested_by=user_id,
            approver_roles=list(spec.approver_roles),
            separation_of_duties=spec.separation_of_duties,
            status="pending",
            created_at=now,
            expires_at=now + timedelta(seconds=spec.ttl_s),
        )
        await self._store.create_approval(approval)
        await self._audit.append(
            tenant_id=tenant_id,
            actor_id=user_id,
            actor_roles=roles,
            action="approval.request",
            resource=tool,
            decision="pending",
            run_id=run_id,
            args_hash=approval.args_hash,
            trace_id=trace_id,
            detail={"approval_id": approval.approval_id},
        )
        await self._notifier.approval_requested(approval)
        return approval

    # ---- decide ------------------------------------------------------------------
    async def decide(
        self,
        approver: RequestContext,
        approval_id: str,
        decision: str,
        args_hash: str,
        reason: str = "",
    ) -> Approval:
        """Record a human decision. Returns the approval in its new state."""
        await self.expire_due(approver.tenant_id)
        if decision not in ("approve", "reject"):
            raise ApprovalError(422, "decision must be approve or reject")
        gate = self._policy.decide(approver.roles, "approval.decide")
        approval = await self._store.get_approval(approver.tenant_id, approval_id)
        if not gate.allowed or approval is None:
            # same answer for "no such approval" and "you may not see it"
            await self._deny(approver, approval_id, "not_allowed")
            raise ApprovalError(404, "approval not found")
        ok, why = self._policy.may_approve(
            ApprovalSpec(
                approver_roles=approval.approver_roles,
                separation_of_duties=approval.separation_of_duties,
            ),
            approver.roles,
            approver.user_id,
            approval.requested_by,
        )
        if not ok:
            await self._deny(approver, approval_id, why, approval)
            raise ApprovalError(403, why)
        if approval.status != "pending":
            raise ApprovalError(409, f"approval is already {approval.status}")
        recomputed = canonical_args_hash(
            approval.tool, approval.arguments, approval.tenant_id, approval.requested_by
        )
        if recomputed != approval.args_hash:
            await self._deny(approver, approval_id, "stored arguments were modified", approval)
            raise ApprovalError(409, "stored arguments do not match their hash")
        if args_hash != approval.args_hash:
            await self._deny(approver, approval_id, "args_hash mismatch", approval)
            raise ApprovalError(409, "the arguments you reviewed do not match this approval")
        won = await self._store.decide_pending(
            approver.tenant_id,
            approval_id,
            "approved" if decision == "approve" else "rejected",
            decided_by=approver.user_id,
            reason=reason[:500],
            now=self._clock(),
        )
        if not won:
            current = await self._store.get_approval(approver.tenant_id, approval_id)
            raise ApprovalError(409, f"approval is already {current.status if current else 'gone'}")
        await self._audit.append(
            tenant_id=approver.tenant_id,
            actor_id=approver.user_id,
            actor_roles=approver.roles,
            action="approval.decide",
            resource=approval.tool,
            decision="approved" if decision == "approve" else "rejected",
            run_id=approval.run_id,
            args_hash=approval.args_hash,
            trace_id=approver.trace_id,
            detail={"approval_id": approval_id, "reason": reason},
        )
        if self._metrics is not None:
            waited = (self._clock() - approval.created_at).total_seconds()
            self._metrics.approval_waited(
                waited, "approved" if decision == "approve" else "rejected"
            )
        fresh = await self._store.get_approval(approver.tenant_id, approval_id)
        assert fresh is not None
        return fresh

    async def _deny(
        self, approver: RequestContext, approval_id: str, why: str, a: Approval | None = None
    ) -> None:
        await self._audit.append(
            tenant_id=approver.tenant_id,
            actor_id=approver.user_id,
            actor_roles=approver.roles,
            action="approval.decide",
            resource=a.tool if a else "",
            decision="refused",
            run_id=a.run_id if a else "",
            args_hash=a.args_hash if a else "",
            trace_id=approver.trace_id,
            detail={"approval_id": approval_id, "why": why},
        )

    # ---- execution handshake -----------------------------------------------------
    async def begin_execution(self, approval: Approval) -> ApprovalProof | None:
        """approved -> executing (single winner). Returns the proof the registry requires."""
        recomputed = canonical_args_hash(
            approval.tool, approval.arguments, approval.tenant_id, approval.requested_by
        )
        if recomputed != approval.args_hash:
            return None
        won = await self._store.transition(
            approval.tenant_id,
            approval.approval_id,
            "approved",
            "executing",
            executing_since=self._clock(),
        )
        if not won:
            return None
        return ApprovalProof(
            approval_id=approval.approval_id,
            tenant_id=approval.tenant_id,
            tool=approval.tool,
            args_hash=approval.args_hash,
        )

    async def finish_execution(self, approval: Approval, result: dict[str, Any]) -> None:
        await self._store.transition(
            approval.tenant_id, approval.approval_id, "executing", "executed", result=result
        )

    # ---- maintenance -------------------------------------------------------------
    async def expire_due(self, tenant_id: str) -> list[Approval]:
        expired = await self._store.expire_due(tenant_id, self._clock())
        for a in expired:
            await self._audit.append(
                tenant_id=tenant_id,
                actor_id="system",
                actor_roles=set(),
                action="approval.expire",
                resource=a.tool,
                decision="expired",
                run_id=a.run_id,
                args_hash=a.args_hash,
                detail={"approval_id": a.approval_id},
            )
        return expired

    async def send_reminders(self, tenant_id: str) -> int:
        now = self._clock()
        sent = 0
        for a in await self._store.list_approvals(tenant_id, ["pending"]):
            if a.reminder_sent_at is None and now - a.created_at >= self._reminder_after:
                if await self._store.transition(
                    tenant_id, a.approval_id, "pending", "pending", reminder_sent_at=now
                ):
                    await self._notifier.approval_reminder(a)
                    sent += 1
        return sent

    async def mark_stuck_indeterminate(self, tenant_id: str) -> list[Approval]:
        """`executing` for too long means the process died mid-call: do not run it again."""
        now = self._clock()
        out: list[Approval] = []
        for a in await self._store.list_approvals(tenant_id, ["executing"]):
            since = a.executing_since or a.created_at
            if now - since >= self._stuck_after and await self._store.transition(
                tenant_id, a.approval_id, "executing", "indeterminate"
            ):
                await self._audit.append(
                    tenant_id=tenant_id,
                    actor_id="system",
                    actor_roles=set(),
                    action="approval.indeterminate",
                    resource=a.tool,
                    decision="indeterminate",
                    run_id=a.run_id,
                    args_hash=a.args_hash,
                    detail={"approval_id": a.approval_id},
                )
                out.append(a)
        return out
