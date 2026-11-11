"""Usage and cost accounting per tenant and user. Costs are ESTIMATES from a config table."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.engine import engine_guard, make_engine_from_settings
from aiplatform.db.postgres_ddl import APP_ROLE
from aiplatform.db.schema import metadata, usage_records
from aiplatform.observability.logging import get_logger

if TYPE_CHECKING:
    from aiplatform.config import Settings

log = get_logger("usage")


class UsageEntry(BaseModel):
    tenant_id: str
    user_id: str
    run_id: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cost_estimate_usd: float | None


class UsageTotals(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_estimate_usd: float = 0.0
    requests: int = 0


class UsageRecorder(Protocol):
    def record(self, entry: UsageEntry) -> None: ...

    def totals(self, tenant_id: str, user_id: str | None = None) -> UsageTotals: ...


class InMemoryUsageRecorder:
    """Dev adapter. Keeps entries in process memory only."""

    def __init__(self) -> None:
        self._entries: dict[str, list[UsageEntry]] = defaultdict(list)

    def record(self, entry: UsageEntry) -> None:
        self._entries[entry.tenant_id].append(entry)

    def totals(self, tenant_id: str, user_id: str | None = None) -> UsageTotals:
        out = UsageTotals()
        for e in self._entries.get(tenant_id, []):
            if user_id is not None and e.user_id != user_id:
                continue
            out.prompt_tokens += e.prompt_tokens
            out.completion_tokens += e.completion_tokens
            out.cost_estimate_usd += e.cost_estimate_usd or 0.0
            out.requests += 1
        return out


class SqlUsageRecorder:
    """Persistent usage recorder backed by SQLite or PostgreSQL (with RLS)."""

    def __init__(self, engine: Engine, *, app_role: str | None = APP_ROLE) -> None:
        self.engine = engine
        self._app_role = app_role

    def _bind(self, conn: Connection, tenant_id: str) -> None:
        if self.engine.dialect.name != "postgresql":
            return
        if self._app_role:
            conn.execute(sa.text(f"SET LOCAL ROLE {self._app_role}"))
        conn.execute(sa.text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})

    def record(self, entry: UsageEntry) -> None:
        if not entry.tenant_id or "\x00" in entry.tenant_id:
            raise ValueError("invalid tenant_id")
        now = datetime.now(UTC)
        try:
            with engine_guard(self.engine), self.engine.begin() as conn:
                self._bind(conn, entry.tenant_id)
                ins = postgresql.insert if conn.dialect.name == "postgresql" else sqlite.insert
                stmt = ins(usage_records).values(
                    tenant_id=entry.tenant_id,
                    run_id=entry.run_id,
                    user_id=entry.user_id,
                    model=entry.model,
                    provider=entry.provider,
                    prompt_tokens=max(entry.prompt_tokens, 0),
                    completion_tokens=max(entry.completion_tokens, 0),
                    cost_estimate_usd=entry.cost_estimate_usd,
                    created_at=now,
                )
                stmt = stmt.on_conflict_do_nothing(
                    index_elements=[usage_records.c.tenant_id, usage_records.c.run_id]
                )
                conn.execute(stmt)
        except Exception:
            log.exception("usage record failed", extra={"tenant_id": entry.tenant_id})

    def totals(self, tenant_id: str, user_id: str | None = None) -> UsageTotals:
        if not tenant_id or "\x00" in tenant_id:
            raise ValueError("invalid tenant_id")
        with engine_guard(self.engine), self.engine.begin() as conn:
            self._bind(conn, tenant_id)
            stmt = sa.select(
                sa.func.coalesce(sa.func.sum(usage_records.c.prompt_tokens), 0),
                sa.func.coalesce(sa.func.sum(usage_records.c.completion_tokens), 0),
                sa.func.coalesce(sa.func.sum(usage_records.c.cost_estimate_usd), 0.0),
                sa.func.count(),
            ).where(usage_records.c.tenant_id == tenant_id)
            if user_id is not None:
                stmt = stmt.where(usage_records.c.user_id == user_id)
            row = conn.execute(stmt).one()
            return UsageTotals(
                prompt_tokens=int(row[0]),
                completion_tokens=int(row[1]),
                cost_estimate_usd=float(row[2]),
                requests=int(row[3]),
            )


def build_usage_recorder(settings: Settings, *, engine: Engine | None = None) -> UsageRecorder:
    """Choose SQL persistence in production/Postgres or when requested; in-memory for dev."""
    if not settings.use_sql_usage():
        return InMemoryUsageRecorder()
    eng = engine or make_engine_from_settings(settings)
    if eng.dialect.name == "sqlite":
        metadata.create_all(eng)
    return SqlUsageRecorder(eng)
