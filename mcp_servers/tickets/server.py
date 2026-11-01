"""Tickets MCP server (stdio). A separate process from the platform.

Trust model: the server is spawned by the platform, so the stdio pipe is the trust boundary. The
platform passes the authenticated caller in the request `_meta` (key `aiplatform/identity`); a
request without a valid identity is refused. Identity is never part of the tool arguments, so the
model cannot choose or alter it. Tool names, risk and limits are owned by the platform's manifests.

Environment: TICKETS_DB_URL (SQLAlchemy URL; required).
"""

from __future__ import annotations

import os
import sys
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from aiplatform.db.engine import make_engine
from aiplatform.db.schema import metadata
from aiplatform.tickets.service import TicketService
from aiplatform.tickets.tools import run_tool
from aiplatform.tools.types import ToolIdentity

IDENTITY_META_KEY = "aiplatform/identity"


def identity_from_meta(meta: Any) -> ToolIdentity:
    raw: Any = None
    if meta is not None:
        extra = getattr(meta, "model_extra", None) or {}
        raw = extra.get(IDENTITY_META_KEY)
        if raw is None and isinstance(meta, dict):
            raw = meta.get(IDENTITY_META_KEY)
    if not isinstance(raw, dict):
        raise ValueError("missing caller identity")
    return ToolIdentity.model_validate(
        {
            "tenant_id": raw.get("tenant_id"),
            "user_id": raw.get("user_id"),
            "roles": frozenset(raw.get("roles") or ()),
        }
    )


def _identity(ctx: Context) -> ToolIdentity:
    try:
        return identity_from_meta(ctx.request_context.meta)
    except ValueError as exc:
        raise ToolError('{"error": "missing caller identity"}') from exc


def build_server(service: TicketService) -> MCPServer:
    server = MCPServer("aiplatform-tickets")

    async def _call(ctx: Context, name: str, arguments: dict[str, Any]) -> str:
        out = await run_tool(service, name, arguments, _identity(ctx))
        if out.is_error:
            raise ToolError(out.content)
        return out.content

    @server.tool(name="tickets_search", description="Search tickets visible to the caller.")
    async def tickets_search(
        ctx: Context,
        query: str = "",
        status: str | None = None,
        limit: int = 10,
    ) -> str:
        identity = _identity(ctx)
        out = await run_tool(
            service, "tickets_search", {"query": query, "status": status, "limit": limit}, identity
        )
        if out.is_error:
            raise ToolError(out.content)
        return out.content

    @server.tool(name="tickets_get", description="Fetch one ticket by id if the caller may see it.")
    async def tickets_get(ctx: Context, ticket_id: str) -> str:
        identity = _identity(ctx)
        out = await run_tool(service, "tickets_get", {"ticket_id": ticket_id}, identity)
        if out.is_error:
            raise ToolError(out.content)
        return out.content

    @server.tool(name="tickets_create", description="Create a ticket for the caller.")
    async def tickets_create(
        ctx: Context, title: str, description: str = "", priority: str = "normal"
    ) -> str:
        return await _call(
            ctx,
            "tickets_create",
            {"title": title, "description": description, "priority": priority},
        )

    @server.tool(name="tickets_update", description="Update fields of a ticket.")
    async def tickets_update(
        ctx: Context,
        ticket_id: str,
        title: str | None = None,
        description: str | None = None,
        priority: str | None = None,
        status: str | None = None,
        assignee_id: str | None = None,
    ) -> str:
        args = {
            "ticket_id": ticket_id,
            "title": title,
            "description": description,
            "priority": priority,
            "status": status,
            "assignee_id": assignee_id,
        }
        return await _call(ctx, "tickets_update", {k: v for k, v in args.items() if v is not None})

    @server.tool(name="tickets_close", description="Close a ticket.")
    async def tickets_close(ctx: Context, ticket_id: str) -> str:
        return await _call(ctx, "tickets_close", {"ticket_id": ticket_id})

    @server.tool(name="tickets_delete", description="Permanently delete a ticket.")
    async def tickets_delete(ctx: Context, ticket_id: str) -> str:
        return await _call(ctx, "tickets_delete", {"ticket_id": ticket_id})

    return server


def main() -> None:
    url = os.environ.get("TICKETS_DB_URL")
    if not url:
        print("TICKETS_DB_URL is required", file=sys.stderr)
        raise SystemExit(2)
    engine = make_engine(url)
    if engine.dialect.name == "sqlite":
        metadata.create_all(engine)
    build_server(TicketService(engine)).run("stdio")


if __name__ == "__main__":
    main()
