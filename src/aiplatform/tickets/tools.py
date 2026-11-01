"""Tool behaviour for the ticket tools, shared by the MCP server and the in-process backend so
the two adapters cannot drift (they are also checked by one contract test suite).
"""

from __future__ import annotations

import json
from typing import Any

from aiplatform.tickets.service import MAX_SEARCH_RESULTS, Ticket, TicketError, TicketService
from aiplatform.tools.types import ToolBackendError, ToolIdentity, ToolOutput

DESCRIPTION_CHARS = 1500


def ticket_json(tk: Ticket) -> dict[str, Any]:
    return {
        "ticket_id": tk.ticket_id,
        "title": tk.title,
        "status": tk.status,
        "priority": tk.priority,
        "requester_id": tk.requester_id,
        "assignee_id": tk.assignee_id,
        "description": tk.description[:DESCRIPTION_CHARS],
        "created_at": tk.created_at.isoformat(),
        "updated_at": tk.updated_at.isoformat(),
    }


def _error(message: str) -> ToolOutput:
    return ToolOutput(content=json.dumps({"error": message}), is_error=True)


async def run_tool(
    service: TicketService, name: str, arguments: dict[str, Any], identity: ToolIdentity
) -> ToolOutput:
    if name == "tickets_get":
        ticket_id = arguments.get("ticket_id")
        if not isinstance(ticket_id, str) or not ticket_id:
            return _error("ticket_id is required")
        found = await service.get(identity, ticket_id)
        if found is None:
            return _error("ticket not found")  # same text for missing and not permitted
        return ToolOutput(content=json.dumps({"ticket": ticket_json(found)}, sort_keys=True))
    if name == "tickets_search":
        status = arguments.get("status")
        if status not in (None, "open", "in_progress", "closed"):
            return _error("invalid status")
        limit = arguments.get("limit", 10)
        if not isinstance(limit, int) or isinstance(limit, bool):
            return _error("limit must be an integer")
        found_list = await service.search(
            identity,
            str(arguments.get("query", "")),
            status=status,
            limit=min(limit, MAX_SEARCH_RESULTS),
        )
        payload = {"count": len(found_list), "tickets": [ticket_json(x) for x in found_list]}
        return ToolOutput(content=json.dumps(payload, sort_keys=True))
    if name in _WRITE_TOOLS:
        try:
            return await _run_write(service, name, arguments, identity)
        except TicketError as exc:
            return _error(str(exc))
    raise ToolBackendError(f"unknown tool {name!r}")


_WRITE_TOOLS = frozenset({"tickets_create", "tickets_update", "tickets_close", "tickets_delete"})
TOOL_NAMES = ["tickets_get", "tickets_search", *sorted(_WRITE_TOOLS)]


async def _run_write(
    service: TicketService, name: str, arguments: dict[str, Any], identity: ToolIdentity
) -> ToolOutput:
    if name == "tickets_create":
        title, description = arguments.get("title"), arguments.get("description", "")
        priority = arguments.get("priority", "normal")
        if not isinstance(title, str) or not isinstance(description, str):
            return _error("title and description must be strings")
        if priority not in ("low", "normal", "high"):
            return _error("invalid priority")
        created = await service.create_for(identity, title, description, priority=priority)
        return ToolOutput(content=json.dumps({"ticket": ticket_json(created)}, sort_keys=True))
    ticket_id = arguments.get("ticket_id")
    if not isinstance(ticket_id, str) or not ticket_id:
        return _error("ticket_id is required")
    if name == "tickets_update":
        changes = {k: v for k, v in arguments.items() if k != "ticket_id" and v is not None}
        updated = await service.update(identity, ticket_id, changes)
        return ToolOutput(content=json.dumps({"ticket": ticket_json(updated)}, sort_keys=True))
    if name == "tickets_close":
        closed = await service.close(identity, ticket_id)
        return ToolOutput(content=json.dumps({"ticket": ticket_json(closed)}, sort_keys=True))
    await service.delete(identity, ticket_id)
    return ToolOutput(content=json.dumps({"deleted": ticket_id}))


class LocalTicketBackend:
    """In-process adapter (dev, tests). The MCP adapter serves the same behaviour out of process."""

    def __init__(self, service: TicketService) -> None:
        self._service = service

    async def list_tools(self) -> list[str]:
        return list(TOOL_NAMES)

    async def call(
        self, name: str, arguments: dict[str, Any], identity: ToolIdentity, *, timeout_s: float
    ) -> ToolOutput:
        return await run_tool(self._service, name, arguments, identity)

    async def aclose(self) -> None:
        return None
