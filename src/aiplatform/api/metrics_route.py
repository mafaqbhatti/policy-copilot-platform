"""GET /metrics (Prometheus text format) and the request-timing ASGI middleware."""

from __future__ import annotations

import hmac
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aiplatform.observability.metrics import CONTENT_TYPE, Metrics
from aiplatform.observability.tracing import Observability

router = APIRouter()


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    """Scrape endpoint. In prod it needs `Authorization: Bearer <AIPLATFORM_METRICS_TOKEN>`."""
    state = request.app.state
    token: str = state.settings.metrics_token
    if state.settings.env == "prod" and not token:
        raise HTTPException(status_code=404)  # not exposed until a token is configured
    if token:
        supplied = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="invalid metrics token")
    m: Metrics = state.metrics
    return Response(content=m.render(), media_type=CONTENT_TYPE)


class MetricsMiddleware:
    """Pure ASGI (not BaseHTTPMiddleware) so SSE streams are timed until their last byte."""

    def __init__(self, app: ASGIApp, obs: Observability) -> None:
        self.app = app
        self.obs = obs
        self.metrics: Metrics = obs.metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        method = scope.get("method", "GET")
        with self.obs.span("http.request", {"http.method": method}) as span:
            try:
                await self.app(scope, receive, send_wrapper)
            finally:
                route: Any = scope.get("route")
                template = getattr(route, "path", None) or "unmatched"  # never the raw path
                span.set_attribute("http.route", template)
                span.set_attribute("http.status_code", status)
                self.metrics.http(template, method, status, time.monotonic() - started)
