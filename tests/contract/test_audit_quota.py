"""Audit log and quota stores behave the same on SQLite and Postgres (RLS bound)."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from aiplatform.limits.quota import SqlQuotaStore
from aiplatform.policy.audit import AuditLog


async def test_audit_append_list_and_tenant_isolation(store_engine: Any) -> None:
    log = AuditLog(store_engine)
    await log.append(
        tenant_id="acme",
        actor_id="alice",
        actor_roles={"employee"},
        action="tool.invoke",
        resource="tickets_get",
        decision="allow",
        rule_id="tools-read",
        run_id="r1",
        args_hash="abc",
        detail={"note": "contact jane.doe@example.com", "n": 3},
    )
    await log.append(
        tenant_id="acme", actor_id="bob", actor_roles={"employee"}, action="chat", decision="deny"
    )
    await log.append(
        tenant_id="globex", actor_id="carol", actor_roles=set(), action="chat", decision="allow"
    )
    acme = await log.list("acme")
    assert [e.actor_id for e in acme] == ["bob", "alice"]  # newest first
    first = acme[1]
    assert first.actor_roles == ["employee"] and first.args_hash == "abc"
    assert "jane.doe@example.com" not in str(first.detail)  # PII redacted before storing
    assert first.detail["n"] == 3
    assert [e.actor_id for e in await log.list("globex")] == ["carol"]
    assert [e.actor_id for e in await log.list("acme", action="chat")] == ["bob"]
    assert [e.actor_id for e in await log.list("acme", run_id="r1")] == ["alice"]


async def test_audit_log_is_append_only_for_the_app_role(store_engine: Any) -> None:
    if store_engine.dialect.name != "postgresql":
        pytest.skip("privilege separation is a Postgres property")
    log = AuditLog(store_engine)
    await log.append(
        tenant_id="acme", actor_id="a", actor_roles=set(), action="x", decision="allow"
    )
    for stmt in ("UPDATE audit_log SET decision = 'deny'", "DELETE FROM audit_log"):
        with pytest.raises(sa.exc.ProgrammingError), store_engine.begin() as conn:
            conn.execute(sa.text("SET LOCAL ROLE aiplatform_app"))
            conn.execute(sa.text("SELECT set_config('app.tenant_id','acme',true)"))
            conn.execute(sa.text(stmt))
    assert len(await log.list("acme")) == 1


async def test_sql_quota_upserts_and_isolates(store_engine: Any) -> None:
    q = SqlQuotaStore(store_engine)
    assert await q.used("acme", "alice") == 0
    await q.add("acme", "alice", 100)
    await q.add("acme", "alice", 50)
    await q.add("acme", "bob", 7)
    await q.add("globex", "alice", 999)
    assert await q.used("acme", "alice") == 150
    assert await q.used("acme", "bob") == 7
    assert await q.used("globex", "alice") == 999
