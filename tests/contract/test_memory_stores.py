"""Conversation + fact store contract: same behaviour on SQLite and Postgres (RLS bound)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from aiplatform.db.schema import memory_facts
from aiplatform.gateway.types import Message
from aiplatform.memory.conversations import ConversationAccessError, ConversationStore
from aiplatform.memory.facts import FactNotFound, FactStore


def _u(text: str) -> Message:
    return Message(role="user", content=text)


def _a(text: str) -> Message:
    return Message(role="assistant", content=text)


async def test_conversation_roundtrip_and_ownership(store_engine: Any) -> None:
    store = ConversationStore(store_engine)
    assert await store.load("acme", "alice", "c1") is None
    await store.append_turn("acme", "alice", "c1", [_u("hi"), _a("hello")], run_id="r1")
    await store.append_turn("acme", "alice", "c1", [_u("again"), _a("yes")], run_id="r2")
    conv = await store.load("acme", "alice", "c1")
    assert conv is not None
    assert [m.content for m in conv.messages] == ["hi", "hello", "again", "yes"]
    assert conv.seqs == [1, 2, 3, 4]
    # Another user in the same tenant gets the same error whether or not the id exists.
    with pytest.raises(ConversationAccessError):
        await store.load("acme", "bob", "c1")
    with pytest.raises(ConversationAccessError):
        await store.append_turn("acme", "bob", "c1", [_u("x")])
    # Another tenant sees nothing at all.
    assert await store.load("globex", "alice", "c1") is None


async def test_summary_watermark_never_moves_backwards(store_engine: Any) -> None:
    store = ConversationStore(store_engine)
    await store.append_turn("acme", "alice", "c1", [_u("a"), _a("b")])
    await store.set_summary("acme", "alice", "c1", "newer", 4)
    await store.set_summary("acme", "alice", "c1", "older", 2)
    conv = await store.load("acme", "alice", "c1")
    assert conv is not None and conv.summary == "newer" and conv.summarized_upto == 4
    await store.set_summary("acme", "mallory", "c1", "hijack", 9)  # not the owner: no effect
    conv = await store.load("acme", "alice", "c1")
    assert conv is not None and conv.summary == "newer"


async def test_delete_conversation_user_and_retention(store_engine: Any) -> None:
    store = ConversationStore(store_engine)
    await store.append_turn("acme", "alice", "c1", [_u("a"), _a("b")])
    await store.append_turn("acme", "alice", "c2", [_u("a"), _a("b")])
    await store.append_turn("acme", "bob", "c3", [_u("a"), _a("b")])
    assert not await store.delete_conversation("acme", "bob", "c1")  # not his
    assert await store.delete_conversation("acme", "alice", "c1")
    assert await store.load("acme", "alice", "c1") is None
    assert await store.delete_user("acme", "alice") == 1
    assert await store.load("acme", "bob", "c3") is not None
    assert await store.purge_older_than("acme", 30) == 0
    assert await store.purge_older_than("acme", 0) >= 1  # everything is older than "now"
    assert await store.load("acme", "bob", "c3") is None


async def test_facts_scope_visibility_and_tenant_isolation(store_engine: Any) -> None:
    facts = FactStore(store_engine)
    a = await facts.add("acme", "alice", "Works in Berlin", source="user")
    assert a is not None and a.scope == "user" and a.user_id == "alice"
    await facts.add("acme", "bob", "Prefers email", source="extractor", conversation_id="c9")
    await facts.add("globex", "alice", "Globex secret preference", source="user")
    with pytest.raises(PermissionError):
        await facts.add("acme", "alice", "Everyone is on VPN", source="admin", scope="tenant")
    await facts.add(
        "acme",
        "admin",
        "Support hours are 9-5",
        source="admin",
        scope="tenant",
        allow_tenant_scope=True,
    )
    alice = {f.text for f in await facts.list_visible("acme", "alice")}
    assert alice == {"Works in Berlin", "Support hours are 9-5"}
    bob = {f.text for f in await facts.list_visible("acme", "bob")}
    assert bob == {"Prefers email", "Support hours are 9-5"}
    only_own = await facts.list_visible("acme", "alice", include_tenant=False)
    assert [f.text for f in only_own] == ["Works in Berlin"]
    globex = [f.text for f in await facts.list_visible("globex", "alice")]
    assert globex == ["Globex secret preference"]


async def test_fact_provenance_dedupe_edit_and_hard_delete(store_engine: Any) -> None:
    facts = FactStore(store_engine)
    f = await facts.add(
        "acme",
        "alice",
        "  Works   in  Berlin ",
        source="extractor",
        conversation_id="c1",
        run_id="r1",
    )
    assert f is not None and f.text == "Works in Berlin"
    assert (f.source, f.source_conversation_id, f.source_run_id) == ("extractor", "c1", "r1")
    assert await facts.add("acme", "alice", "Works in Berlin", source="user") is None  # dedupe
    edited = await facts.edit("acme", "alice", f.fact_id, "Works in Munich")
    assert edited.text == "Works in Munich" and edited.source == "user"
    with pytest.raises(FactNotFound):
        await facts.edit("acme", "bob", f.fact_id, "hijacked")
    with pytest.raises(FactNotFound):
        await facts.delete("acme", "bob", f.fact_id)
    with pytest.raises(FactNotFound):
        await facts.delete("globex", "alice", f.fact_id)
    await facts.delete("acme", "alice", f.fact_id)
    assert await facts.list_visible("acme", "alice") == []
    with pytest.raises(FactNotFound):
        await facts.delete("acme", "alice", f.fact_id)


async def test_tenant_facts_cannot_be_edited_or_deleted_by_users(store_engine: Any) -> None:
    facts = FactStore(store_engine)
    t = await facts.add(
        "acme", "admin", "Policy fact", source="admin", scope="tenant", allow_tenant_scope=True
    )
    assert t is not None
    with pytest.raises(FactNotFound):
        await facts.edit("acme", "alice", t.fact_id, "defaced")
    with pytest.raises(FactNotFound):
        await facts.delete("acme", "alice", t.fact_id)
    assert await facts.delete_all_for_user("acme", "alice") == 0
    assert [f.text for f in await facts.list_visible("acme", "alice")] == ["Policy fact"]


async def test_retention_expiry_hides_and_purges(store_engine: Any) -> None:
    facts = FactStore(store_engine, retention_days=30)
    f = await facts.add("acme", "alice", "Short lived", source="user")
    assert f is not None and f.expires_at is not None
    assert f.expires_at > datetime.now(UTC) + timedelta(days=29)
    with store_engine.begin() as conn:
        if store_engine.dialect.name == "postgresql":
            conn.execute(sa.text("SET LOCAL ROLE aiplatform_app"))
            conn.execute(sa.text("SELECT set_config('app.tenant_id','acme',true)"))
        conn.execute(
            sa.update(memory_facts)
            .where(memory_facts.c.fact_id == f.fact_id)
            .values(expires_at=datetime.now(UTC) - timedelta(days=1))
        )
    assert await facts.list_visible("acme", "alice") == []
    assert await facts.purge_expired("acme") == 1
    keep = FactStore(store_engine, retention_days=None)
    k = await keep.add("acme", "alice", "Forever", source="user")
    assert k is not None and k.expires_at is None


async def test_fact_length_limit(store_engine: Any) -> None:
    facts = FactStore(store_engine)
    with pytest.raises(ValueError):
        await facts.add("acme", "alice", "x" * 1000, source="user")
    assert await facts.add("acme", "alice", "   ", source="user") is None
    with pytest.raises(ValueError):
        await facts.add("", "alice", "x", source="user")
