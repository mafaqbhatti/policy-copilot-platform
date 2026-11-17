"""Baseline demo ticket dataset and tenant-scoped demo reset helper (SQLite & Postgres RLS)."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.schema import agent_runs, approvals, metadata, run_steps
from aiplatform.db.schema import tickets as tickets_table
from aiplatform.db.store import SqlStore
from aiplatform.tickets.service import TicketService

DEMO_TENANT = "acme"
DEMO_TICKETS: tuple[tuple[str, str, str, str], ...] = (
    ("alice", "VPN keeps disconnecting", "Drops every 10 minutes on the office wifi.", "T-1"),
    ("bob", "Laptop battery swollen", "The battery pushes up the trackpad.", "T-2"),
    ("alice", "Printer jam on floor 3", "Paper stuck in tray 2.", "T-3"),
)


class _DemoResetStore(SqlStore):
    async def reset(self, tenant_id: str) -> dict[str, int]:
        def work(c: Connection) -> dict[str, int]:
            appr_del = c.execute(
                sa.delete(approvals).where(approvals.c.tenant_id == tenant_id)
            ).rowcount
            steps_del = c.execute(
                sa.delete(run_steps).where(run_steps.c.tenant_id == tenant_id)
            ).rowcount
            runs_del = c.execute(
                sa.delete(agent_runs).where(agent_runs.c.tenant_id == tenant_id)
            ).rowcount
            tix_del = c.execute(
                sa.delete(tickets_table).where(tickets_table.c.tenant_id == tenant_id)
            ).rowcount
            return {
                "approvals_deleted": int(appr_del or 0),
                "steps_deleted": int(steps_del or 0),
                "runs_deleted": int(runs_del or 0),
                "tickets_deleted": int(tix_del or 0),
            }

        return await self._run(tenant_id, work)


async def reset_demo_state(engine: Engine, tenant_id: str) -> dict[str, int]:
    """Reset tickets, runs, and approvals for the demo tenant back to baseline DEMO_TICKETS."""
    if engine.dialect.name == "sqlite":
        metadata.create_all(engine)
    counts = await _DemoResetStore(engine).reset(tenant_id)
    tickets = TicketService(engine)
    created = 0
    for requester, title, description, ticket_id in DEMO_TICKETS:
        await tickets.create(tenant_id, requester, title, description, ticket_id=ticket_id)
        created += 1
    counts["tickets_created"] = created
    return counts
