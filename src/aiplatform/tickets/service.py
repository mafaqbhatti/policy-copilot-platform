"""Ticket storage with per-user access control. Tenant-scoped (RLS on Postgres).

Visibility: a requester sees their own tickets; users holding an agent role see every ticket in
their tenant. "Not found" and "not allowed" are indistinguishable to the caller.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.postgres_ddl import APP_ROLE
from aiplatform.db.schema import tickets as t
from aiplatform.db.store import SqlStore
from aiplatform.tools.types import ToolIdentity

Status = Literal["open", "in_progress", "closed"]
Priority = Literal["low", "normal", "high"]
MAX_SEARCH_RESULTS = 20


class Ticket(BaseModel):
    tenant_id: str
    ticket_id: str
    title: str
    description: str
    status: str
    priority: str
    requester_id: str
    assignee_id: str | None
    created_at: datetime
    updated_at: datetime


class TicketError(Exception):
    """A tool-level failure with a message that is safe to show the caller."""


EDITABLE_BY_REQUESTER = frozenset({"title", "description"})
EDITABLE_BY_AGENT = frozenset({"title", "description", "priority", "status", "assignee_id"})


class TicketService(SqlStore):
    def __init__(
        self,
        engine: Engine,
        *,
        agent_roles: frozenset[str] = frozenset({"it-agent"}),
        app_role: str | None = APP_ROLE,
    ) -> None:
        super().__init__(engine, app_role=app_role)
        self._agent_roles = agent_roles

    def _visible(self, identity: ToolIdentity) -> sa.ColumnElement[bool]:
        if identity.roles & self._agent_roles:
            return sa.true()
        return t.c.requester_id == identity.user_id

    async def create(
        self,
        tenant_id: str,
        requester_id: str,
        title: str,
        description: str = "",
        *,
        priority: Priority = "normal",
        ticket_id: str | None = None,
    ) -> Ticket:
        tid = ticket_id or f"T-{uuid.uuid4().hex[:8]}"

        def work(c: Connection) -> Ticket:
            now = datetime.now(UTC)
            row: dict[str, Any] = {
                "tenant_id": tenant_id,
                "ticket_id": tid,
                "title": title[:200],
                "description": description,
                "status": "open",
                "priority": priority,
                "requester_id": requester_id,
                "assignee_id": None,
                "created_at": now,
                "updated_at": now,
            }
            c.execute(sa.insert(t).values(**row))
            return Ticket(**row)

        return await self._run(tenant_id, work)

    async def get(self, identity: ToolIdentity, ticket_id: str) -> Ticket | None:
        def work(c: Connection) -> Ticket | None:
            row = c.execute(
                sa.select(t).where(
                    t.c.tenant_id == identity.tenant_id,
                    t.c.ticket_id == ticket_id,
                    self._visible(identity),
                )
            ).first()
            return Ticket.model_validate(row._mapping) if row else None

        return await self._run(identity.tenant_id, work)

    async def search(
        self,
        identity: ToolIdentity,
        query: str = "",
        *,
        status: Status | None = None,
        limit: int = 10,
    ) -> list[Ticket]:
        limit = max(1, min(limit, MAX_SEARCH_RESULTS))
        words = [w.lower() for w in query.split()][:8]

        def work(c: Connection) -> list[Ticket]:
            conds: list[sa.ColumnElement[bool]] = [
                t.c.tenant_id == identity.tenant_id,
                self._visible(identity),
            ]
            if status:
                conds.append(t.c.status == status)
            for w in words:  # every word must appear in title or description
                conds.append(
                    sa.or_(
                        sa.func.lower(t.c.title).contains(w, autoescape=True),
                        sa.func.lower(t.c.description).contains(w, autoescape=True),
                    )
                )
            stmt = (
                sa.select(t)
                .where(*conds)
                .order_by(t.c.updated_at.desc(), t.c.ticket_id)
                .limit(limit)
            )
            return [Ticket.model_validate(r._mapping) for r in c.execute(stmt).all()]

        return await self._run(identity.tenant_id, work)

    # ---- writes ------------------------------------------------------------------
    def _is_agent(self, identity: ToolIdentity) -> bool:
        return bool(identity.roles & self._agent_roles)

    async def create_for(
        self,
        identity: ToolIdentity,
        title: str,
        description: str = "",
        *,
        priority: Priority = "normal",
    ) -> Ticket:
        """The requester is always the authenticated caller, never an argument."""
        if not title.strip():
            raise TicketError("title is required")
        return await self.create(
            identity.tenant_id, identity.user_id, title.strip(), description, priority=priority
        )

    async def update(
        self, identity: ToolIdentity, ticket_id: str, changes: dict[str, Any]
    ) -> Ticket:
        if not changes:
            raise TicketError("nothing to update")
        allowed = EDITABLE_BY_AGENT if self._is_agent(identity) else EDITABLE_BY_REQUESTER
        if set(changes) - allowed:
            raise TicketError("not permitted")
        if "status" in changes and changes["status"] not in ("open", "in_progress"):
            raise TicketError("use the close tool to close a ticket")
        if "priority" in changes and changes["priority"] not in ("low", "normal", "high"):
            raise TicketError("invalid priority")
        if "title" in changes and not str(changes["title"]).strip():
            raise TicketError("title is required")

        def work(c: Connection) -> Ticket:
            row = c.execute(
                sa.select(t).where(
                    t.c.tenant_id == identity.tenant_id,
                    t.c.ticket_id == ticket_id,
                    self._visible(identity),
                )
            ).first()
            if row is None:
                raise TicketError("ticket not found")
            if row.status == "closed":
                raise TicketError("ticket is closed")
            values = {k: (str(v)[:200] if k == "title" else v) for k, v in changes.items()}
            values["updated_at"] = datetime.now(UTC)
            c.execute(
                sa.update(t)
                .where(t.c.tenant_id == identity.tenant_id, t.c.ticket_id == ticket_id)
                .values(**values)
            )
            fresh = c.execute(
                sa.select(t).where(t.c.tenant_id == identity.tenant_id, t.c.ticket_id == ticket_id)
            ).one()
            return Ticket.model_validate(fresh._mapping)

        return await self._run(identity.tenant_id, work)

    async def close(self, identity: ToolIdentity, ticket_id: str) -> Ticket:
        def work(c: Connection) -> Ticket:
            res = c.execute(
                sa.update(t)
                .where(
                    t.c.tenant_id == identity.tenant_id,
                    t.c.ticket_id == ticket_id,
                    self._visible(identity),
                    t.c.status != "closed",
                )
                .values(status="closed", updated_at=datetime.now(UTC))
            )
            row = c.execute(
                sa.select(t).where(
                    t.c.tenant_id == identity.tenant_id,
                    t.c.ticket_id == ticket_id,
                    self._visible(identity),
                )
            ).first()
            if row is None:
                raise TicketError("ticket not found")
            if not res.rowcount:
                raise TicketError("ticket is already closed")  # idempotent re-run is harmless
            return Ticket.model_validate(row._mapping)

        return await self._run(identity.tenant_id, work)

    async def delete(self, identity: ToolIdentity, ticket_id: str) -> None:
        if not self._is_agent(identity):
            raise TicketError("not permitted")

        def work(c: Connection) -> None:
            res = c.execute(
                sa.delete(t).where(t.c.tenant_id == identity.tenant_id, t.c.ticket_id == ticket_id)
            )
            if not res.rowcount:
                raise TicketError("ticket not found")

        await self._run(identity.tenant_id, work)
