"""Liveness, readiness and graceful drain."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx

from aiplatform.gateway import FakeLLMProvider
from tests.integration.agent_helpers import make_app, seed


def http(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_ready_when_database_and_tools_are_up(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'p.db'}"
    await seed(url)
    app = make_app(url, FakeLLMProvider())
    async with http(app) as c:
        r = await c.get("/readyz")
        assert r.status_code == 200
        assert r.json()["checks"]["database"] == "ok" and r.json()["checks"]["tools"] == "ok"
        assert (await c.get("/healthz")).json() == {"status": "ok"}


async def test_not_ready_when_database_is_unreachable_but_still_alive(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'p.db'}"
    await seed(url)
    app = make_app(url, FakeLLMProvider())

    class Broken:
        pool = None

        def connect(self) -> Any:
            raise RuntimeError("secret-host:5432 refused")

    app.state.db_engine = Broken()
    async with http(app) as c:
        r = await c.get("/readyz")
        assert r.status_code == 503 and r.json()["checks"]["database"] == "fail"
        assert "secret-host" not in r.text  # no error text in probe bodies
        assert (await c.get("/healthz")).status_code == 200  # liveness never touches the database


async def test_draining_flips_readiness_refuses_new_work_and_waits_for_inflight(
    tmp_path: Path,
) -> None:
    url = f"sqlite:///{tmp_path / 'p.db'}"
    await seed(url)
    app = make_app(url, FakeLLMProvider())
    life = app.state.lifecycle
    async with http(app) as c:
        life.enter()  # a request that is still running
        drained = asyncio.create_task(life.drain(grace_s=2.0))
        await asyncio.sleep(0.05)
        assert (await c.get("/readyz")).status_code == 503
        assert (await c.get("/readyz")).json()["status"] == "draining"
        refused = await c.post(
            "/v1/chat",
            json={"message": "hi"},
            headers={"x-tenant-id": "acme", "x-user-id": "a", "x-roles": "employee"},
        )
        assert refused.status_code == 503 and refused.headers["retry-after"] == "1"
        assert (await c.get("/healthz")).status_code == 200
        assert not drained.done()  # still waiting for the in-flight request
        life.leave()
        assert await drained is True


async def test_drain_gives_up_after_the_grace_period(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'p.db'}"
    await seed(url)
    app = make_app(url, FakeLLMProvider())
    life = app.state.lifecycle
    life.enter()
    assert await life.drain(grace_s=0.1) is False
    assert life.inflight == 1
