"""User-data deletion and purge: same behaviour on SQLite and Postgres (RLS bound)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aiplatform.db.schema import agent_runs
from aiplatform.db.store import SqlStore
from aiplatform.gateway.types import Message
from aiplatform.limits.quota import SqlQuotaStore
from aiplatform.memory.conversations import ConversationStore
from aiplatform.memory.facts import FactStore
from aiplatform.memory.service import MemoryConfig, MemoryService
from aiplatform.memory.tokens import ApproxTokenCounter
from aiplatform.retention.service import RetentionService


def build(engine: Any) -> tuple[RetentionService, ConversationStore, FactStore, SqlQuotaStore]:
    conversations = ConversationStore(engine)
    facts = FactStore(engine)
    memory = MemoryService(conversations, facts, ApproxTokenCounter(4.0), MemoryConfig())
    quota = SqlQuotaStore(engine)
    return RetentionService(engine, memory, quota), conversations, facts, quota


class _Raw(SqlStore):
    """Direct row access through the same tenant-bound path the platform uses."""

    async def put_run(self, tenant: str, user: str, run_id: str, state: str, age_days: int) -> None:
        when = datetime.now(UTC) - timedelta(days=age_days)

        def work(c: Connection) -> None:
            c.execute(
                sa.insert(agent_runs).values(
                    tenant_id=tenant, run_id=run_id, user_id=user, roles=["employee"],
                    conversation_id="c", state=state, user_text="t", messages=[],
                    pending_calls=[], created_at=when, updated_at=when,
                )
            )  # fmt: skip

        await self._run(tenant, work)

    async def run_ids(self, tenant: str) -> set[str]:
        def work(c: Connection) -> set[str]:
            rows = c.execute(sa.select(agent_runs.c.run_id).where(agent_runs.c.tenant_id == tenant))
            return {r[0] for r in rows}

        return await self._run(tenant, work)


async def test_delete_user_data_is_scoped_to_user_and_tenant(store_engine: Any) -> None:
    svc, conversations, facts, quota = build(store_engine)
    raw = _Raw(store_engine)
    for tenant in ("acme", "globex"):
        for user in ("alice", "bob"):
            await conversations.append_turn(
                tenant, user, f"c-{user}", [Message(role="user", content="hi")]
            )
            await facts.add(tenant, user, f"{user} likes aisle seats", source="user")
            await quota.add(tenant, user, 100)
    await raw.put_run("acme", "bob", "done", "completed", 0)
    await raw.put_run("acme", "bob", "waiting", "awaiting_approval", 0)
    await raw.put_run("acme", "alice", "alices", "completed", 0)

    out = await svc.delete_user_data("acme", "bob")
    assert out["conversations"] == 1 and out["memory_facts"] == 1 and out["usage_days"] == 1
    assert out["agent_runs"] == 1 and out["skipped_active_runs"] == 1
    assert await raw.run_ids("acme") == {"waiting", "alices"}
    assert await conversations.load("acme", "bob", "c-bob") is None
    assert await conversations.load("acme", "alice", "c-alice") is not None
    assert await conversations.load("globex", "bob", "c-bob") is not None  # same name, other tenant
    assert await quota.used("acme", "bob") == 0 and await quota.used("globex", "bob") == 100
    assert await quota.tenant_used("acme") == 100 and await quota.tenant_used("globex") == 200
    assert [f.text for f in await facts.list_visible("globex", "bob")] == ["bob likes aisle seats"]


async def test_purge_removes_only_old_terminal_runs(store_engine: Any) -> None:
    svc, _, _, _ = build(store_engine)
    raw = _Raw(store_engine)
    await raw.put_run("acme", "a", "old-done", "completed", 40)
    await raw.put_run("acme", "a", "old-waiting", "awaiting_approval", 40)
    await raw.put_run("acme", "a", "new-done", "completed", 1)
    await raw.put_run("globex", "a", "g-old", "completed", 40)
    out = await svc.purge("acme", 30)
    assert out["agent_runs"] == 1
    assert await raw.run_ids("acme") == {"old-waiting", "new-done"}
    assert await raw.run_ids("globex") == {"g-old"}
