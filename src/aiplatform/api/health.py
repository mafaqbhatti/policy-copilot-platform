"""Liveness, readiness and graceful shutdown.

- `/healthz`: the process is up. It never touches a dependency, so a slow database cannot get the
  container restarted.
- `/readyz`: this replica can serve traffic: database reachable, tool servers match their
  manifests. 503 while a check fails or while the replica is draining (shutdown began), so the load
  balancer stops sending new requests before the process exits. Bodies carry check names and
  ok/fail only, never error text.
- Draining: on shutdown the replica flips to not-ready, refuses new work with 503, waits up to
  `shutdown_grace_s` for in-flight requests to finish, then closes its resources.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aiplatform.db.engine import engine_guard

router = APIRouter()
PROBE_PATHS = {"/healthz", "/readyz"}
CHECK_CACHE_S = 2.0


class Lifecycle:
    def __init__(self) -> None:
        self.draining = False
        self.inflight = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._cached: tuple[float, dict[str, str]] | None = None

    def enter(self) -> None:
        self.inflight += 1
        self._idle.clear()

    def leave(self) -> None:
        self.inflight -= 1
        if self.inflight <= 0:
            self.inflight = 0
            self._idle.set()

    async def drain(self, grace_s: float) -> bool:
        """Stop taking new work and wait for in-flight requests. True when everything finished."""
        self.draining = True
        try:
            await asyncio.wait_for(self._idle.wait(), timeout=grace_s)
        except TimeoutError:
            return False
        return True


class LifecycleMiddleware:
    """Counts in-flight requests and refuses new ones (503) once draining."""

    def __init__(self, app: ASGIApp, lifecycle: Lifecycle) -> None:
        self.app = app
        self.lifecycle = lifecycle

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in PROBE_PATHS:
            await self.app(scope, receive, send)
            return
        if self.lifecycle.draining:
            body = b'{"detail":"server is shutting down"}'
            start: Message = {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", b"1"),
                    (b"connection", b"close"),
                ],
            }
            await send(start)
            await send({"type": "http.response.body", "body": body})
            return
        self.lifecycle.enter()
        try:
            await self.app(scope, receive, send)
        finally:
            self.lifecycle.leave()


def _ping(engine: Engine) -> None:
    with engine_guard(engine), engine.connect() as conn:
        conn.execute(sa.text("SELECT 1"))


async def _run_checks(request: Request) -> dict[str, str]:
    state = request.app.state
    timeout: float = state.settings.ready_check_timeout_s
    checks: dict[str, str] = {}
    try:
        await asyncio.wait_for(asyncio.to_thread(_ping, state.db_engine), timeout=timeout)
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "fail"
    bundle = state.agent
    if bundle is None:
        checks["tools"] = "disabled"
    else:
        try:
            await asyncio.wait_for(bundle.registry.verify_backends(), timeout=timeout)
            checks["tools"] = "ok"
        except Exception:
            checks["tools"] = "fail"
    checks["retrieval"] = "ok" if state.retriever is not None else "disabled"
    return checks


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    life: Lifecycle = request.app.state.lifecycle
    if life.draining:
        return JSONResponse({"status": "draining", "checks": {}}, status_code=503)
    now = time.monotonic()
    cached = life._cached
    if cached is not None and now - cached[0] < CHECK_CACHE_S:
        checks = cached[1]
    else:
        checks = await _run_checks(request)
        life._cached = (now, checks)
    ok = all(v != "fail" for v in checks.values())
    body: dict[str, Any] = {"status": "ready" if ok else "not_ready", "checks": checks}
    return JSONResponse(body, status_code=200 if ok else 503)
