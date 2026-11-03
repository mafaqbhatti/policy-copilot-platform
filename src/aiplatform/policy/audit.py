"""Append-only audit log. The API offers no update or delete; on Postgres the application role
has no UPDATE/DELETE privilege on the table. Details must never contain raw arguments or PII:
use the argument hash, and values pass through redaction."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.engine import Connection

from aiplatform.db.schema import audit_log as al
from aiplatform.db.store import SqlStore
from aiplatform.observability.redaction import redact_text


class AuditEntry(BaseModel):
    tenant_id: str
    audit_id: str
    ts: datetime
    actor_id: str
    actor_roles: list[str]
    action: str
    resource: str
    decision: str
    rule_id: str
    run_id: str
    args_hash: str
    trace_id: str
    detail: dict[str, Any]


def _clean(detail: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in detail.items():
        if isinstance(v, str):
            out[k] = redact_text(v)[:500]
        elif isinstance(v, bool | int | float) or v is None:
            out[k] = v
        else:
            out[k] = redact_text(str(v))[:500]
    return out


class AuditLog(SqlStore):
    async def append(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        actor_roles: frozenset[str] | set[str],
        action: str,
        resource: str = "",
        decision: str,
        rule_id: str = "",
        run_id: str = "",
        args_hash: str = "",
        trace_id: str = "",
        detail: dict[str, Any] | None = None,
    ) -> str:
        audit_id = uuid.uuid4().hex

        def work(c: Connection) -> None:
            c.execute(
                sa.insert(al).values(
                    tenant_id=tenant_id,
                    audit_id=audit_id,
                    ts=datetime.now(UTC),
                    actor_id=actor_id,
                    actor_roles=sorted(actor_roles),
                    action=action,
                    resource=resource,
                    decision=decision,
                    rule_id=rule_id,
                    run_id=run_id,
                    args_hash=args_hash,
                    trace_id=trace_id,
                    detail=_clean(detail or {}),
                )
            )

        await self._run(tenant_id, work)
        return audit_id

    async def list(
        self,
        tenant_id: str,
        *,
        limit: int = 100,
        action: str | None = None,
        run_id: str | None = None,
        cursor: tuple[datetime, str] | None = None,  # (ts, audit_id) of the last row seen
    ) -> list[AuditEntry]:
        def work(c: Connection) -> list[AuditEntry]:
            stmt = sa.select(al).where(al.c.tenant_id == tenant_id)
            if action:
                stmt = stmt.where(al.c.action == action)
            if run_id:
                stmt = stmt.where(al.c.run_id == run_id)
            if cursor is not None:
                ts, last_id = cursor
                stmt = stmt.where(
                    sa.or_(al.c.ts < ts, sa.and_(al.c.ts == ts, al.c.audit_id > last_id))
                )
            stmt = stmt.order_by(al.c.ts.desc(), al.c.audit_id).limit(min(limit, 500))
            return [AuditEntry.model_validate(r._mapping) for r in c.execute(stmt).all()]

        return await self._run(tenant_id, work)
