"""Delete one user's data on request, and purge old data on a schedule (privacy, layer 05/12).

What is deleted: conversations and messages, memory facts, daily usage counters, and the user's
finished agent runs with their steps and finished approvals. What is deliberately kept:
- tickets: business records owned by the tenant (delete them with the ticket tools and approval);
- the audit log: append-only by design, holds ids and rule names but no message text; retention of
  audit rows is a separate, deployment-specific decision (docs/DECISIONS.md D-046);
- runs still active (running or awaiting approval): reported in `skipped_active_runs`.
All statements are scoped by tenant_id; the tenant comes from the admin's own token, never from the
request body.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.schema import agent_runs as runs
from aiplatform.db.schema import approvals as appr
from aiplatform.db.schema import run_steps as steps
from aiplatform.db.schema import usage_counters as usage
from aiplatform.db.store import SqlStore
from aiplatform.limits.quota import QuotaStore
from aiplatform.memory.service import MemoryService

TERMINAL_RUN_STATES = ("completed", "error", "cancelled")
TERMINAL_APPROVALS = ("executed", "rejected", "expired", "indeterminate")


class _RunData(SqlStore):
    async def delete_user_runs(self, tenant_id: str, user_id: str) -> tuple[int, int]:
        """Returns (runs deleted, active runs skipped)."""

        def work(c: Connection) -> tuple[int, int]:
            ids = [
                r[0]
                for r in c.execute(
                    sa.select(runs.c.run_id).where(
                        runs.c.tenant_id == tenant_id,
                        runs.c.user_id == user_id,
                        runs.c.state.in_(TERMINAL_RUN_STATES),
                    )
                )
            ]
            active = c.execute(
                sa.select(sa.func.count())
                .select_from(runs)
                .where(
                    runs.c.tenant_id == tenant_id,
                    runs.c.user_id == user_id,
                    runs.c.state.not_in(TERMINAL_RUN_STATES),
                )
            ).scalar_one()
            return self._delete_runs(c, tenant_id, ids), int(active)

        return await self._run(tenant_id, work)

    async def purge_runs(self, tenant_id: str, older_than: datetime) -> int:
        def work(c: Connection) -> int:
            ids = [
                r[0]
                for r in c.execute(
                    sa.select(runs.c.run_id).where(
                        runs.c.tenant_id == tenant_id,
                        runs.c.state.in_(TERMINAL_RUN_STATES),
                        runs.c.updated_at < older_than,
                    )
                )
            ]
            return self._delete_runs(c, tenant_id, ids)

        return await self._run(tenant_id, work)

    async def purge_usage(self, tenant_id: str, before_day: str) -> int:
        def work(c: Connection) -> int:
            result = c.execute(
                sa.delete(usage).where(usage.c.tenant_id == tenant_id, usage.c.day < before_day)
            )
            return int(result.rowcount or 0)

        return await self._run(tenant_id, work)

    @staticmethod
    def _delete_runs(c: Connection, tenant_id: str, run_ids: list[str]) -> int:
        for start in range(0, len(run_ids), 200):
            chunk = run_ids[start : start + 200]
            c.execute(
                sa.delete(appr).where(
                    appr.c.tenant_id == tenant_id,
                    appr.c.run_id.in_(chunk),
                    appr.c.status.in_(TERMINAL_APPROVALS),
                )
            )
            c.execute(
                sa.delete(steps).where(steps.c.tenant_id == tenant_id, steps.c.run_id.in_(chunk))
            )
            c.execute(
                sa.delete(runs).where(runs.c.tenant_id == tenant_id, runs.c.run_id.in_(chunk))
            )
        return len(run_ids)


class RetentionService:
    def __init__(
        self, engine: Engine, memory: MemoryService | None, quota: QuotaStore | None
    ) -> None:
        self._runs = _RunData(engine)
        self._memory = memory
        self._quota = quota

    async def delete_user_data(self, tenant_id: str, user_id: str) -> dict[str, int]:
        done: dict[str, int] = {}
        if self._memory is not None:
            done["conversations"] = await self._memory.conversations.delete_user(tenant_id, user_id)
            done["memory_facts"] = await self._memory.facts.delete_all_for_user(tenant_id, user_id)
        done["agent_runs"], done["skipped_active_runs"] = await self._runs.delete_user_runs(
            tenant_id, user_id
        )
        if self._quota is not None:
            done["usage_days"] = await self._quota.delete_user(tenant_id, user_id)
        return done

    async def purge(self, tenant_id: str, days: int) -> dict[str, int]:
        if days < 1:
            raise ValueError("days must be at least 1")
        now = datetime.now(UTC)
        cutoff = now - timedelta(days=days)
        done: dict[str, int] = {}
        if self._memory is not None:
            done["conversations"] = await self._memory.conversations.purge_older_than(
                tenant_id, days
            )
            done["memory_facts_expired"] = await self._memory.facts.purge_expired(tenant_id)
        done["agent_runs"] = await self._runs.purge_runs(tenant_id, cutoff)
        done["usage_days"] = await self._runs.purge_usage(tenant_id, cutoff.strftime("%Y-%m-%d"))
        return done
