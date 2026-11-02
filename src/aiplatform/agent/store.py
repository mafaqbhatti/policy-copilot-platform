"""Persistence for agent runs, steps and approvals (SQLite dev, Postgres prod with RLS).

Every state change of an approval is a compare-and-swap on the current status, so two approvers
(or a double click, or two instances) cannot both win.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aiplatform.agent.models import AgentRun, Approval, ApprovalStatus
from aiplatform.db.schema import agent_runs as ar
from aiplatform.db.schema import approvals as ap
from aiplatform.db.schema import run_steps as rs
from aiplatform.db.store import SqlStore
from aiplatform.gateway.types import Message, ToolCall


def _utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything stored here is UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def _run(row: Any) -> AgentRun:
    d = dict(row._mapping)
    d["messages"] = [Message.model_validate(m) for m in d["messages"]]
    d["pending_calls"] = [ToolCall.model_validate(c) for c in d["pending_calls"]]
    d["roles"] = frozenset(d["roles"])
    d["created_at"], d["updated_at"] = _utc(d["created_at"]), _utc(d["updated_at"])
    return AgentRun.model_validate(d)


def _approval(row: Any) -> Approval:
    d = dict(row._mapping)
    for k in ("created_at", "expires_at", "reminder_sent_at", "decided_at", "executing_since"):
        d[k] = _utc(d[k])
    return Approval.model_validate(d)


class AgentStore(SqlStore):
    # ---- runs --------------------------------------------------------------------
    async def create_run(self, run: AgentRun) -> None:
        def work(c: Connection) -> None:
            c.execute(
                sa.insert(ar).values(
                    tenant_id=run.tenant_id,
                    run_id=run.run_id,
                    user_id=run.user_id,
                    roles=sorted(run.roles),
                    conversation_id=run.conversation_id,
                    trace_id=run.trace_id,
                    state=run.state,
                    user_text=run.user_text,
                    messages=[m.model_dump() for m in run.messages],
                    pending_calls=[x.model_dump() for x in run.pending_calls],
                    steps_used=run.steps_used,
                    final_text=run.final_text,
                    error_code=run.error_code,
                    prompt_tokens=run.prompt_tokens,
                    completion_tokens=run.completion_tokens,
                    created_at=run.created_at,
                    updated_at=run.updated_at,
                )
            )

        await self._run(run.tenant_id, work)

    async def save_run(self, run: AgentRun) -> None:
        def work(c: Connection) -> None:
            c.execute(
                sa.update(ar)
                .where(ar.c.tenant_id == run.tenant_id, ar.c.run_id == run.run_id)
                .values(
                    state=run.state,
                    messages=[m.model_dump() for m in run.messages],
                    pending_calls=[x.model_dump() for x in run.pending_calls],
                    steps_used=run.steps_used,
                    final_text=run.final_text,
                    error_code=run.error_code,
                    prompt_tokens=run.prompt_tokens,
                    completion_tokens=run.completion_tokens,
                    updated_at=datetime.now(UTC),
                )
            )

        await self._run(run.tenant_id, work)

    async def get_run(self, tenant_id: str, run_id: str) -> AgentRun | None:
        def work(c: Connection) -> AgentRun | None:
            row = c.execute(
                sa.select(ar).where(ar.c.tenant_id == tenant_id, ar.c.run_id == run_id)
            ).first()
            return _run(row) if row else None

        return await self._run(tenant_id, work)

    async def add_step(
        self,
        tenant_id: str,
        run_id: str,
        kind: str,
        name: str,
        status: str,
        *,
        args_hash: str = "",
        detail: dict[str, Any] | None = None,
    ) -> int:
        def work(c: Connection) -> int:
            last = c.execute(
                sa.select(sa.func.coalesce(sa.func.max(rs.c.step_no), 0)).where(
                    rs.c.tenant_id == tenant_id, rs.c.run_id == run_id
                )
            ).scalar_one()
            n = int(last) + 1
            c.execute(
                sa.insert(rs).values(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    step_no=n,
                    kind=kind,
                    name=name,
                    status=status,
                    args_hash=args_hash,
                    detail=detail or {},
                    created_at=datetime.now(UTC),
                )
            )
            return n

        return await self._run(tenant_id, work)

    async def list_steps(self, tenant_id: str, run_id: str) -> list[dict[str, Any]]:
        def work(c: Connection) -> list[dict[str, Any]]:
            rows = c.execute(
                sa.select(rs.c.step_no, rs.c.kind, rs.c.name, rs.c.status, rs.c.args_hash)
                .where(rs.c.tenant_id == tenant_id, rs.c.run_id == run_id)
                .order_by(rs.c.step_no)
            ).all()
            return [dict(r._mapping) for r in rows]

        return await self._run(tenant_id, work)

    # ---- approvals ---------------------------------------------------------------
    async def create_approval(self, a: Approval) -> None:
        def work(c: Connection) -> None:
            c.execute(sa.insert(ap).values(**a.model_dump()))

        await self._run(a.tenant_id, work)

    async def get_approval(self, tenant_id: str, approval_id: str) -> Approval | None:
        def work(c: Connection) -> Approval | None:
            row = c.execute(
                sa.select(ap).where(ap.c.tenant_id == tenant_id, ap.c.approval_id == approval_id)
            ).first()
            return _approval(row) if row else None

        return await self._run(tenant_id, work)

    async def get_approval_for_call(
        self, tenant_id: str, run_id: str, tool_call_id: str
    ) -> Approval | None:
        def work(c: Connection) -> Approval | None:
            row = c.execute(
                sa.select(ap).where(
                    ap.c.tenant_id == tenant_id,
                    ap.c.run_id == run_id,
                    ap.c.tool_call_id == tool_call_id,
                )
            ).first()
            return _approval(row) if row else None

        return await self._run(tenant_id, work)

    async def list_runs_in_state(
        self, tenant_id: str, state: str, limit: int = 100
    ) -> list[AgentRun]:
        def work(c: Connection) -> list[AgentRun]:
            rows = c.execute(
                sa.select(ar)
                .where(ar.c.tenant_id == tenant_id, ar.c.state == state)
                .order_by(ar.c.created_at)
                .limit(limit)
            ).all()
            return [_run(r) for r in rows]

        return await self._run(tenant_id, work)

    async def list_approvals(
        self, tenant_id: str, statuses: list[ApprovalStatus], *, limit: int = 100
    ) -> list[Approval]:
        def work(c: Connection) -> list[Approval]:
            rows = c.execute(
                sa.select(ap)
                .where(ap.c.tenant_id == tenant_id, ap.c.status.in_(statuses))
                .order_by(ap.c.created_at, ap.c.approval_id)
                .limit(limit)
            ).all()
            return [_approval(r) for r in rows]

        return await self._run(tenant_id, work)

    async def transition(
        self,
        tenant_id: str,
        approval_id: str,
        from_status: ApprovalStatus,
        to_status: ApprovalStatus,
        **values: Any,
    ) -> bool:
        """Compare-and-swap: True only for the single caller that moved it out of from_status."""

        def work(c: Connection) -> bool:
            res = c.execute(
                sa.update(ap)
                .where(
                    ap.c.tenant_id == tenant_id,
                    ap.c.approval_id == approval_id,
                    ap.c.status == from_status,
                )
                .values(status=to_status, **values)
            )
            return bool(res.rowcount)

        return await self._run(tenant_id, work)

    async def decide_pending(
        self,
        tenant_id: str,
        approval_id: str,
        to_status: ApprovalStatus,
        *,
        decided_by: str,
        reason: str,
        now: datetime,
    ) -> bool:
        """pending -> approved/rejected, only while not expired (checked in the same statement)."""

        def work(c: Connection) -> bool:
            res = c.execute(
                sa.update(ap)
                .where(
                    ap.c.tenant_id == tenant_id,
                    ap.c.approval_id == approval_id,
                    ap.c.status == "pending",
                    ap.c.expires_at > now,
                )
                .values(
                    status=to_status, decided_by=decided_by, decided_at=now, decision_reason=reason
                )
            )
            return bool(res.rowcount)

        return await self._run(tenant_id, work)

    async def expire_due(self, tenant_id: str, now: datetime) -> list[Approval]:
        def work(c: Connection) -> list[Approval]:
            rows = c.execute(
                sa.select(ap).where(
                    ap.c.tenant_id == tenant_id, ap.c.status == "pending", ap.c.expires_at <= now
                )
            ).all()
            done: list[Approval] = []
            for row in rows:
                res = c.execute(
                    sa.update(ap)
                    .where(
                        ap.c.tenant_id == tenant_id,
                        ap.c.approval_id == row.approval_id,
                        ap.c.status == "pending",
                    )
                    .values(status="expired")
                )
                if res.rowcount:
                    a = _approval(row)
                    a.status = "expired"
                    done.append(a)
            return done

        return await self._run(tenant_id, work)
