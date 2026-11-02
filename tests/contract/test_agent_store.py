"""AgentStore: runs, steps and approvals behave the same on SQLite and Postgres (RLS bound)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from aiplatform.agent.models import AgentRun, Approval
from aiplatform.agent.store import AgentStore
from aiplatform.gateway.types import Message, ToolCall

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def make_run(tenant: str = "acme", run_id: str = "r1") -> AgentRun:
    return AgentRun(
        tenant_id=tenant,
        run_id=run_id,
        user_id="alice",
        roles=frozenset({"employee"}),
        conversation_id="c1",
        user_text="hi",
        messages=[Message(role="user", content="hi")],
        pending_calls=[ToolCall(id="k1", name="tickets_close", arguments={"ticket_id": "T-1"})],
        created_at=NOW,
        updated_at=NOW,
    )


def make_approval(tenant: str = "acme", approval_id: str = "a1", ttl_s: int = 60) -> Approval:
    return Approval(
        tenant_id=tenant,
        approval_id=approval_id,
        run_id="r1",
        tool_call_id="k1",
        tool="tickets_close",
        arguments={"ticket_id": "T-1"},
        args_hash="h" * 64,
        requested_by="alice",
        approver_roles=["it-agent"],
        separation_of_duties=True,
        status="pending",
        created_at=NOW,
        expires_at=NOW + timedelta(seconds=ttl_s),
    )


async def test_run_roundtrip_state_filter_and_tenant_isolation(store_engine: Any) -> None:
    store = AgentStore(store_engine)
    run = make_run()
    await store.create_run(run)
    got = await store.get_run("acme", "r1")
    assert (
        got is not None
        and got.roles == {"employee"}
        and got.pending_calls[0].name == "tickets_close"
    )
    assert got.messages[0].content == "hi"
    assert await store.get_run("globex", "r1") is None
    run.state, run.steps_used = "awaiting_approval", 2
    await store.save_run(run)
    assert [r.run_id for r in await store.list_runs_in_state("acme", "awaiting_approval")] == ["r1"]
    assert await store.list_runs_in_state("globex", "awaiting_approval") == []
    await store.create_run(make_run("globex", "r1"))  # same id, other tenant
    assert (await store.get_run("globex", "r1")).tenant_id == "globex"  # type: ignore[union-attr]


async def test_steps_are_ordered_per_run(store_engine: Any) -> None:
    store = AgentStore(store_engine)
    await store.create_run(make_run())
    for kind, name in [("llm", "m"), ("tool", "tickets_get"), ("llm", "m")]:
        await store.add_step("acme", "r1", kind, name, "ok", args_hash="x", detail={"n": 1})
    steps = await store.list_steps("acme", "r1")
    assert [s["kind"] for s in steps] == ["llm", "tool", "llm"]
    assert await store.list_steps("globex", "r1") == []


async def test_approval_roundtrip_lookup_and_isolation(store_engine: Any) -> None:
    store = AgentStore(store_engine)
    await store.create_approval(make_approval())
    a = await store.get_approval("acme", "a1")
    assert (
        a is not None and a.arguments == {"ticket_id": "T-1"} and a.approver_roles == ["it-agent"]
    )
    assert (await store.get_approval_for_call("acme", "r1", "k1")).approval_id == "a1"  # type: ignore[union-attr]
    assert await store.get_approval("globex", "a1") is None
    assert await store.get_approval_for_call("globex", "r1", "k1") is None
    assert [x.approval_id for x in await store.list_approvals("acme", ["pending"])] == ["a1"]
    assert await store.list_approvals("globex", ["pending"]) == []


async def test_only_one_decider_wins_and_expiry_is_enforced_in_the_statement(
    store_engine: Any,
) -> None:
    store = AgentStore(store_engine)
    await store.create_approval(make_approval())
    results = await asyncio.gather(
        *[
            store.decide_pending("acme", "a1", "approved", decided_by=f"u{i}", reason="", now=NOW)
            for i in range(6)
        ]
    )
    assert results.count(True) == 1
    await store.create_approval(make_approval(approval_id="a2", ttl_s=10))
    late = NOW + timedelta(seconds=11)
    assert not await store.decide_pending(
        "acme", "a2", "approved", decided_by="u", reason="", now=late
    )
    assert [a.approval_id for a in await store.expire_due("acme", late)] == ["a2"]
    assert await store.expire_due("acme", late) == []  # idempotent
    assert (await store.get_approval("acme", "a2")).status == "expired"  # type: ignore[union-attr]


async def test_transition_is_compare_and_swap(store_engine: Any) -> None:
    store = AgentStore(store_engine)
    await store.create_approval(make_approval())
    assert await store.decide_pending("acme", "a1", "approved", decided_by="u", reason="r", now=NOW)
    wins = await asyncio.gather(
        *[
            store.transition("acme", "a1", "approved", "executing", executing_since=NOW)
            for _ in range(5)
        ]
    )
    assert wins.count(True) == 1
    assert not await store.transition("globex", "a1", "executing", "executed")
    assert await store.transition("acme", "a1", "executing", "executed", result={"ok": True})
    done = await store.get_approval("acme", "a1")
    assert done is not None and done.status == "executed" and done.result == {"ok": True}
    assert done.decided_by == "u" and done.decision_reason == "r"
