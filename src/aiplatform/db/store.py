"""Shared plumbing for tenant-scoped SQL stores (memory, tickets).

Every call names its tenant. On Postgres the transaction drops to the RLS-restricted application
role and binds `app.tenant_id`, so a missing WHERE clause still cannot cross tenants. On SQLite
(dev adapter) isolation relies on the explicit tenant_id predicates in each query.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.engine import engine_guard
from aiplatform.db.postgres_ddl import APP_ROLE

T = TypeVar("T")


class SqlStore:
    def __init__(self, engine: Engine, *, app_role: str | None = APP_ROLE) -> None:
        self.engine = engine
        self._app_role = app_role

    def _bind(self, conn: Connection, tenant_id: str) -> None:
        if self.engine.dialect.name != "postgresql":
            return
        if self._app_role:
            conn.execute(sa.text(f"SET LOCAL ROLE {self._app_role}"))
        conn.execute(sa.text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})

    async def _run(self, tenant_id: str, fn: Callable[[Connection], T]) -> T:
        if not tenant_id or "\x00" in tenant_id:
            raise ValueError("invalid tenant_id")

        def work() -> T:
            with engine_guard(self.engine), self.engine.begin() as conn:
                self._bind(conn, tenant_id)
                return fn(conn)

        return await asyncio.to_thread(work)
