"""Write/destructive ticket tools: same behaviour on the in-process and MCP adapters."""

from __future__ import annotations

import json
from typing import Any

from aiplatform.tools.types import ToolIdentity
from tests.tools.conftest import AGENT, ALICE, BOB, CAROL


async def call(
    backend: Any, name: str, args: dict[str, Any], who: ToolIdentity
) -> tuple[bool, dict[str, Any]]:
    out = await backend.call(name, args, who, timeout_s=15)
    return out.is_error, json.loads(out.content)


async def test_create_uses_the_callers_identity_never_an_argument(ticket_backend: Any) -> None:
    err, body = await call(
        ticket_backend,
        "tickets_create",
        {"title": "New monitor", "description": "27 inch", "priority": "high"},
        ALICE,
    )
    assert not err
    t = body["ticket"]
    assert (t["requester_id"], t["status"], t["priority"]) == ("alice", "open", "high")
    # visible to alice, invisible to bob, and created in alice's tenant only
    assert not (await call(ticket_backend, "tickets_get", {"ticket_id": t["ticket_id"]}, ALICE))[0]
    assert (await call(ticket_backend, "tickets_get", {"ticket_id": t["ticket_id"]}, BOB))[0]
    assert (await call(ticket_backend, "tickets_get", {"ticket_id": t["ticket_id"]}, CAROL))[0]
    err, bad = await call(ticket_backend, "tickets_create", {"title": "   "}, ALICE)
    assert err and bad == {"error": "title is required"}
    err, bad = await call(
        ticket_backend, "tickets_create", {"title": "x", "priority": "urgent"}, ALICE
    )
    assert err


async def test_requester_may_edit_text_but_not_triage_fields(ticket_backend: Any) -> None:
    err, body = await call(
        ticket_backend, "tickets_update", {"ticket_id": "T-1", "title": "VPN broken at home"}, ALICE
    )
    assert not err and body["ticket"]["title"] == "VPN broken at home"
    for field, value in [("priority", "high"), ("status", "in_progress"), ("assignee_id", "ivy")]:
        err, denied = await call(
            ticket_backend, "tickets_update", {"ticket_id": "T-1", field: value}, ALICE
        )
        assert err and denied == {"error": "not permitted"}, field
    # someone else's ticket looks nonexistent
    err, hidden = await call(
        ticket_backend, "tickets_update", {"ticket_id": "T-2", "title": "x"}, ALICE
    )
    assert err and hidden == {"error": "ticket not found"}
    err, empty = await call(ticket_backend, "tickets_update", {"ticket_id": "T-1"}, ALICE)
    assert err and empty == {"error": "nothing to update"}


async def test_agent_triage_and_cross_tenant_boundary(ticket_backend: Any) -> None:
    err, body = await call(
        ticket_backend,
        "tickets_update",
        {"ticket_id": "T-2", "priority": "high", "status": "in_progress", "assignee_id": "ivy"},
        AGENT,
    )
    assert not err
    assert (body["ticket"]["priority"], body["ticket"]["assignee_id"]) == ("high", "ivy")
    err, closed_via_update = await call(
        ticket_backend, "tickets_update", {"ticket_id": "T-2", "status": "closed"}, AGENT
    )
    assert err and "close tool" in closed_via_update["error"]
    # the acme agent cannot touch globex's T-1 (same id, other tenant)
    _, globex = await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, CAROL)
    assert globex["ticket"]["title"] == "Globex VPN"
    await call(ticket_backend, "tickets_update", {"ticket_id": "T-1", "title": "changed"}, AGENT)
    _, still = await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, CAROL)
    assert still["ticket"]["title"] == "Globex VPN"


async def test_close_then_closed_tickets_are_frozen(ticket_backend: Any) -> None:
    err, body = await call(ticket_backend, "tickets_close", {"ticket_id": "T-3"}, ALICE)
    assert not err and body["ticket"]["status"] == "closed"
    err, again = await call(ticket_backend, "tickets_close", {"ticket_id": "T-3"}, ALICE)
    assert err and again == {"error": "ticket is already closed"}
    err, frozen = await call(
        ticket_backend, "tickets_update", {"ticket_id": "T-3", "title": "x"}, ALICE
    )
    assert err and frozen == {"error": "ticket is closed"}
    err, other = await call(ticket_backend, "tickets_close", {"ticket_id": "T-2"}, ALICE)
    assert err and other == {"error": "ticket not found"}  # not hers


async def test_delete_is_agent_only_and_tenant_scoped(ticket_backend: Any) -> None:
    err, denied = await call(ticket_backend, "tickets_delete", {"ticket_id": "T-1"}, ALICE)
    assert err and denied == {"error": "not permitted"}  # even for her own ticket
    err, gone = await call(ticket_backend, "tickets_delete", {"ticket_id": "T-1"}, AGENT)
    assert not err and gone == {"deleted": "T-1"}
    assert (await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, ALICE))[0]
    err, missing = await call(ticket_backend, "tickets_delete", {"ticket_id": "T-1"}, AGENT)
    assert err and missing == {"error": "ticket not found"}
    _, globex = await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, CAROL)
    assert globex["ticket"]["title"] == "Globex VPN"  # the other tenant's T-1 survived
