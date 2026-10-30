"""Long-term memory: scoped facts with provenance, list/edit/hard-delete and retention.

Scopes: "user" facts are visible only to their owner; "tenant" facts are visible to every user of
the tenant and may only be written by an explicit admin path (`allow_tenant_scope=True`, wired to
the policy engine in Milestone 4). Nothing here ever crosses tenants. Deletes are hard deletes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.postgres_ddl import APP_ROLE
from aiplatform.db.schema import memory_facts as mf
from aiplatform.db.store import SqlStore

Scope = Literal["user", "tenant"]
Source = Literal["user", "extractor", "admin"]
MAX_FACT_CHARS = 300


class FactNotFound(Exception):
    pass


class MemoryFact(BaseModel):
    tenant_id: str
    fact_id: str
    scope: Scope
    user_id: str  # "" for tenant scope
    text: str
    source: Source
    source_conversation_id: str = ""
    source_run_id: str = ""
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def normalize(text: str) -> str:
    return " ".join(text.split())


def _row(r: Any) -> MemoryFact:
    return MemoryFact.model_validate(r._mapping)


class FactStore(SqlStore):
    def __init__(
        self, engine: Engine, *, retention_days: int | None = 365, app_role: str | None = APP_ROLE
    ) -> None:
        super().__init__(engine, app_role=app_role)
        self._retention_days = retention_days

    def _expiry(self, now: datetime) -> datetime | None:
        return now + timedelta(days=self._retention_days) if self._retention_days else None

    async def add(
        self,
        tenant_id: str,
        user_id: str,
        text: str,
        *,
        source: Source,
        scope: Scope = "user",
        allow_tenant_scope: bool = False,
        conversation_id: str = "",
        run_id: str = "",
    ) -> MemoryFact | None:
        """Returns None for an empty or already-stored fact (dedupe on normalized text)."""
        text = normalize(text)
        if not text:
            return None
        if len(text) > MAX_FACT_CHARS:
            raise ValueError(f"fact longer than {MAX_FACT_CHARS} characters")
        if scope == "tenant" and not allow_tenant_scope:
            raise PermissionError("tenant-scoped facts require an admin path")
        owner = user_id if scope == "user" else ""

        def work(c: Connection) -> MemoryFact | None:
            now = _now()
            exists = c.execute(
                sa.select(mf.c.fact_id).where(
                    mf.c.tenant_id == tenant_id,
                    mf.c.scope == scope,
                    mf.c.user_id == owner,
                    mf.c.text == text,
                )
            ).first()
            if exists is not None:
                return None
            fact_id = uuid.uuid4().hex
            c.execute(
                sa.insert(mf).values(
                    tenant_id=tenant_id,
                    fact_id=fact_id,
                    scope=scope,
                    user_id=owner,
                    text=text,
                    source=source,
                    source_conversation_id=conversation_id,
                    source_run_id=run_id,
                    created_at=now,
                    updated_at=now,
                    expires_at=self._expiry(now),
                )
            )
            return MemoryFact(
                tenant_id=tenant_id,
                fact_id=fact_id,
                scope=scope,
                user_id=owner,
                text=text,
                source=source,
                source_conversation_id=conversation_id,
                source_run_id=run_id,
                created_at=now,
                updated_at=now,
                expires_at=self._expiry(now),
            )

        return await self._run(tenant_id, work)

    async def list_visible(
        self, tenant_id: str, user_id: str, *, include_tenant: bool = True
    ) -> list[MemoryFact]:
        """The user's own facts plus tenant-wide facts; expired facts are never returned."""

        def work(c: Connection) -> list[MemoryFact]:
            own = sa.and_(mf.c.scope == "user", mf.c.user_id == user_id)
            cond = sa.or_(own, mf.c.scope == "tenant") if include_tenant else own
            stmt = (
                sa.select(mf)
                .where(
                    mf.c.tenant_id == tenant_id,
                    cond,
                    sa.or_(mf.c.expires_at.is_(None), mf.c.expires_at > _now()),
                )
                .order_by(mf.c.created_at.desc(), mf.c.fact_id)
            )
            return [_row(r) for r in c.execute(stmt).all()]

        return await self._run(tenant_id, work)

    async def edit(self, tenant_id: str, user_id: str, fact_id: str, text: str) -> MemoryFact:
        """A user may edit only their own user-scoped facts. An edit makes the user the source."""
        text = normalize(text)
        if not text or len(text) > MAX_FACT_CHARS:
            raise ValueError("invalid fact text")

        def work(c: Connection) -> MemoryFact:
            now = _now()
            res = c.execute(
                sa.update(mf)
                .where(
                    mf.c.tenant_id == tenant_id,
                    mf.c.fact_id == fact_id,
                    mf.c.scope == "user",
                    mf.c.user_id == user_id,
                )
                .values(text=text, source="user", updated_at=now)
            )
            if not res.rowcount:
                raise FactNotFound(fact_id)
            row = c.execute(
                sa.select(mf).where(mf.c.tenant_id == tenant_id, mf.c.fact_id == fact_id)
            ).one()
            return _row(row)

        return await self._run(tenant_id, work)

    async def delete(self, tenant_id: str, user_id: str, fact_id: str) -> None:
        def work(c: Connection) -> None:
            res = c.execute(
                sa.delete(mf).where(
                    mf.c.tenant_id == tenant_id,
                    mf.c.fact_id == fact_id,
                    mf.c.scope == "user",
                    mf.c.user_id == user_id,
                )
            )
            if not res.rowcount:
                raise FactNotFound(fact_id)

        await self._run(tenant_id, work)

    async def delete_all_for_user(self, tenant_id: str, user_id: str) -> int:
        def work(c: Connection) -> int:
            res = c.execute(
                sa.delete(mf).where(
                    mf.c.tenant_id == tenant_id, mf.c.scope == "user", mf.c.user_id == user_id
                )
            )
            return int(res.rowcount or 0)

        return await self._run(tenant_id, work)

    async def purge_expired(self, tenant_id: str) -> int:
        def work(c: Connection) -> int:
            res = c.execute(
                sa.delete(mf).where(
                    mf.c.tenant_id == tenant_id,
                    mf.c.expires_at.is_not(None),
                    mf.c.expires_at <= _now(),
                )
            )
            return int(res.rowcount or 0)

        return await self._run(tenant_id, work)
