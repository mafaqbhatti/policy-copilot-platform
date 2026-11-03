"""Daily token quota per user (UTC day). Counts provider-reported tokens."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection

from aiplatform.db.schema import usage_counters as uc
from aiplatform.db.store import SqlStore


def today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def seconds_until_utc_midnight(now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    nxt = (now.replace(hour=0, minute=0, second=0, microsecond=0)).timestamp() + 86400
    return max(1, int(nxt - now.timestamp()))


class QuotaStore(Protocol):
    async def used(self, tenant_id: str, user_id: str) -> int: ...

    async def tenant_used(self, tenant_id: str) -> int: ...

    async def add(self, tenant_id: str, user_id: str, tokens: int) -> None: ...

    async def delete_user(self, tenant_id: str, user_id: str) -> int: ...


class InMemoryQuotaStore:
    def __init__(self) -> None:
        self._tokens: dict[tuple[str, str, str], int] = defaultdict(int)

    async def used(self, tenant_id: str, user_id: str) -> int:
        return self._tokens[(tenant_id, user_id, today())]

    async def tenant_used(self, tenant_id: str) -> int:
        day = today()
        return sum(v for (t, _, d), v in self._tokens.items() if t == tenant_id and d == day)

    async def add(self, tenant_id: str, user_id: str, tokens: int) -> None:
        self._tokens[(tenant_id, user_id, today())] += max(tokens, 0)

    async def delete_user(self, tenant_id: str, user_id: str) -> int:
        keys = [k for k in self._tokens if k[0] == tenant_id and k[1] == user_id]
        for key in keys:
            del self._tokens[key]
        return len(keys)


class SqlQuotaStore(SqlStore):
    async def used(self, tenant_id: str, user_id: str) -> int:
        def work(c: Connection) -> int:
            row = c.execute(
                sa.select(uc.c.tokens).where(
                    uc.c.tenant_id == tenant_id, uc.c.user_id == user_id, uc.c.day == today()
                )
            ).first()
            return int(row[0]) if row else 0

        return await self._run(tenant_id, work)

    async def tenant_used(self, tenant_id: str) -> int:
        def work(c: Connection) -> int:
            total = c.execute(
                sa.select(sa.func.coalesce(sa.func.sum(uc.c.tokens), 0)).where(
                    uc.c.tenant_id == tenant_id, uc.c.day == today()
                )
            ).scalar_one()
            return int(total)

        return await self._run(tenant_id, work)

    async def delete_user(self, tenant_id: str, user_id: str) -> int:
        def work(c: Connection) -> int:
            result = c.execute(
                sa.delete(uc).where(uc.c.tenant_id == tenant_id, uc.c.user_id == user_id)
            )
            return int(result.rowcount or 0)

        return await self._run(tenant_id, work)

    async def add(self, tenant_id: str, user_id: str, tokens: int) -> None:
        def work(c: Connection) -> None:
            ins = postgresql.insert if c.dialect.name == "postgresql" else sqlite.insert
            stmt = ins(uc).values(
                tenant_id=tenant_id, user_id=user_id, day=today(), tokens=max(tokens, 0), requests=1
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[uc.c.tenant_id, uc.c.user_id, uc.c.day],
                set_={
                    "tokens": uc.c.tokens + stmt.excluded.tokens,
                    "requests": uc.c.requests + 1,
                },
            )
            c.execute(stmt)

        await self._run(tenant_id, work)
