"""Tests for idempotent seed-demo and admin-only POST /v1/admin/demo/reset."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.cli import DEMO_TICKETS, seed_demo
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider
from aiplatform.tickets.service import TicketService
from aiplatform.tools.types import ToolIdentity

ROOT = Path(__file__).resolve().parents[2]


def _headers(user: str, roles: str, tenant: str = "acme") -> dict[str, str]:
    return {"x-tenant-id": tenant, "x-user-id": user, "x-roles": roles}


async def test_seed_demo_is_idempotent_and_admin_reset_restores_tickets(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'demo.sqlite3').as_posix()}"
    cfg = Settings(
        env="test",
        db_url=db_url,
        prompts_dir=ROOT / "prompts",
        llm_provider="fake",
        demo_tenant_id="acme",
    )
    # Seed twice: both runs succeed idempotently
    await seed_demo(cfg, ROOT / "evals" / "corpus")
    await seed_demo(cfg, ROOT / "evals" / "corpus")

    app = create_app(cfg, llm=FakeLLMProvider())
    client = TestClient(app)

    # Non-tenant-admin roles are rejected with 403
    for user, roles in (
        ("alice", "employee"),
        ("ivy", "it-agent"),
        ("bob", "it-admin"),
        ("erin", "exec"),
    ):
        r = client.post("/v1/admin/demo/reset", headers=_headers(user, roles))
        assert r.status_code == 403

    # tenant-admin on a DIFFERENT tenant is rejected with 403
    wrong_tenant = client.post(
        "/v1/admin/demo/reset",
        headers=_headers("ada", "tenant-admin", tenant="other-corp"),
    )
    assert wrong_tenant.status_code == 403

    # Mutate tickets: close T-3 and create an extra ticket T-99
    svc = TicketService(app.state.db_engine)
    agent = ToolIdentity(tenant_id="acme", user_id="ivy", roles=frozenset({"it-agent"}))
    await svc.close(agent, "T-3")
    await svc.create("acme", "alice", "Extra ticket", "Should vanish on reset", ticket_id="T-99")
    assert (await svc.get(agent, "T-3")).status == "closed"
    assert len(await svc.search(agent, limit=20)) == 4

    # tenant-admin on demo tenant resets state cleanly
    ok = client.post("/v1/admin/demo/reset", headers=_headers("ada", "tenant-admin"))
    assert ok.status_code == 200
    body = ok.json()
    assert body["tenant_id"] == "acme"
    assert body["reset"]["tickets_deleted"] == 4
    assert body["reset"]["tickets_created"] == len(DEMO_TICKETS)

    # Baseline tickets are restored and open; T-99 is gone
    restored = await svc.search(agent, limit=20)
    assert {t.ticket_id for t in restored} == {"T-1", "T-2", "T-3"}
    assert all(t.status == "open" for t in restored)
    app.state.db_engine.dispose()
