"""Ticket tool contract: identical behaviour from the in-process and MCP stdio adapters."""

from __future__ import annotations

import json
from typing import Any

from aiplatform.tools.types import ToolIdentity
from tests.tools.conftest import AGENT, ALICE, CAROL


async def call(
    backend: Any, name: str, args: dict[str, Any], who: ToolIdentity
) -> tuple[bool, dict[str, Any]]:
    out = await backend.call(name, args, who, timeout_s=15)
    return out.is_error, json.loads(out.content)


async def test_backend_serves_the_registered_tools(ticket_backend: Any) -> None:
    assert set(await ticket_backend.list_tools()) >= {"tickets_get", "tickets_search"}


async def test_get_own_ticket_and_hide_others(ticket_backend: Any) -> None:
    err, body = await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, ALICE)
    assert not err and body["ticket"]["title"] == "VPN broken"
    assert body["ticket"]["requester_id"] == "alice"
    # bob's ticket: indistinguishable from a ticket that does not exist
    err, other = await call(ticket_backend, "tickets_get", {"ticket_id": "T-2"}, ALICE)
    err2, missing = await call(ticket_backend, "tickets_get", {"ticket_id": "T-999"}, ALICE)
    assert err and err2 and other == missing == {"error": "ticket not found"}


async def test_agents_see_every_ticket_in_their_tenant_only(ticket_backend: Any) -> None:
    err, body = await call(ticket_backend, "tickets_get", {"ticket_id": "T-2"}, AGENT)
    assert not err and body["ticket"]["requester_id"] == "bob"
    err, listing = await call(ticket_backend, "tickets_search", {}, AGENT)
    assert {t["ticket_id"] for t in listing["tickets"]} == {"T-1", "T-2", "T-3", "T-4"}
    assert all("Globex" not in t["title"] for t in listing["tickets"])


async def test_same_ticket_id_in_two_tenants_never_mixes(ticket_backend: Any) -> None:
    _, acme = await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, ALICE)
    _, globex = await call(ticket_backend, "tickets_get", {"ticket_id": "T-1"}, CAROL)
    assert acme["ticket"]["title"] == "VPN broken"
    assert globex["ticket"]["title"] == "Globex VPN"
    # An acme agent cannot reach globex's ticket either; globex's own ids are separate.
    err, _ = await call(ticket_backend, "tickets_get", {"ticket_id": "T-2"}, CAROL)
    assert err


async def test_search_scopes_filters_and_limits(ticket_backend: Any) -> None:
    _, mine = await call(ticket_backend, "tickets_search", {}, ALICE)
    assert {t["ticket_id"] for t in mine["tickets"]} == {"T-1", "T-3"}
    _, vpn = await call(ticket_backend, "tickets_search", {"query": "vpn"}, ALICE)
    assert [t["ticket_id"] for t in vpn["tickets"]] == ["T-1"]
    _, both = await call(ticket_backend, "tickets_search", {"query": "vpn home"}, ALICE)
    assert both["count"] == 1  # every word must match
    _, none = await call(ticket_backend, "tickets_search", {"query": "vpn printer"}, ALICE)
    assert none["count"] == 0
    _, one = await call(ticket_backend, "tickets_search", {"limit": 1}, AGENT)
    assert one["count"] == 1
    # SQL wildcards in the query are literals, not patterns.
    _, wild = await call(ticket_backend, "tickets_search", {"query": "%"}, AGENT)
    assert wild["count"] == 0
    _, wild2 = await call(ticket_backend, "tickets_search", {"query": "bat_ery"}, AGENT)
    assert wild2["count"] == 0


async def test_status_filter_and_invalid_status(ticket_backend: Any) -> None:
    _, opened = await call(ticket_backend, "tickets_search", {"status": "open"}, ALICE)
    assert opened["count"] == 2
    _, closed = await call(ticket_backend, "tickets_search", {"status": "closed"}, ALICE)
    assert closed["count"] == 0
    err, body = await call(ticket_backend, "tickets_search", {"status": "deleted"}, ALICE)
    assert err and "error" in body


async def test_sql_injection_strings_are_inert(ticket_backend: Any) -> None:
    for payload in ["x' OR '1'='1", "'; DROP TABLE tickets; --", 'T-1" OR 1=1 --']:
        err, body = await call(ticket_backend, "tickets_get", {"ticket_id": payload}, ALICE)
        assert err and body == {"error": "ticket not found"}
        _, found = await call(ticket_backend, "tickets_search", {"query": payload}, ALICE)
        assert found["count"] == 0
    _, still = await call(ticket_backend, "tickets_search", {}, ALICE)
    assert still["count"] == 2


async def test_identity_cannot_be_overridden_through_arguments(ticket_backend: Any) -> None:
    # Even if the registry were bypassed, extra identity-looking arguments change nothing.
    _, body = await call(
        ticket_backend,
        "tickets_search",
        {"query": "", "tenant_id": "globex", "user_id": "bob"},
        ALICE,
    )
    assert {t["ticket_id"] for t in body["tickets"]} == {"T-1", "T-3"}
    assert all(t["requester_id"] == "alice" for t in body["tickets"])
