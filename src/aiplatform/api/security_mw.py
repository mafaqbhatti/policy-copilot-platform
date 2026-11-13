"""Pure-ASGI HTTP hardening middlewares: security headers and request body size limit.

Pure ASGI (not Starlette's BaseHTTPMiddleware) so SSE streams pass through unbuffered.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc"})
_API_CSP = "default-src 'none'; frame-ancestors 'none'"
_DOCS_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "frame-ancestors 'none'"
)
_DEV_INDEX_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'none'"
)


class _BodyTooLargeError(Exception):
    pass


class SecurityHeadersMiddleware:
    """Attach standard browser & API security headers to every HTTP response."""

    def __init__(self, app: ASGIApp, *, env: str) -> None:
        self.app = app
        self._prod = env == "prod"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if path in _DOCS_PATHS:
            csp = _DOCS_CSP
        elif path == "/":
            csp = _DEV_INDEX_CSP
        else:
            csp = _API_CSP

        extra: list[tuple[bytes, bytes]] = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
            (b"content-security-policy", csp.encode("ascii")),
        ]
        if self._prod:
            extra.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for key, val in extra:
                    if key not in present:
                        headers.append((key, val))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


class RequestSizeLimitMiddleware:
    """Reject HTTP request bodies larger than `max_bytes` with HTTP 413."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    declared = int(value.decode("ascii").strip())
                except ValueError:
                    await _send_json_error(send, 400, b'{"detail":"invalid content-length"}')
                    return
                if declared > self.max_bytes:
                    await _send_json_error(send, 413, b'{"detail":"request body too large"}')
                    return
                break

        received = 0
        too_large = False
        sent_413 = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received += len(chunk)
                if received > self.max_bytes:
                    too_large = True
                    raise _BodyTooLargeError()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started, sent_413
            if too_large:
                if not response_started and not sent_413:
                    sent_413 = True
                    response_started = True
                    await _send_json_error(send, 413, b'{"detail":"request body too large"}')
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLargeError:
            if not response_started and not sent_413:
                await _send_json_error(send, 413, b'{"detail":"request body too large"}')


async def _send_json_error(
    send: Send, status: int, body: bytes, extra_headers: list[tuple[bytes, bytes]] | None = None
) -> None:
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


_DEMO_PAUSED_PREFIXES = (
    "/v1/chat",
    "/v1/agent",
    "/v1/approvals",
    "/v1/memory",
    "/v1/conversations",
)
_DEMO_PAUSED_BODY = (
    b'{"detail":"The public demo is temporarily paused for maintenance.","code":"demo_paused"}'
)


class DemoPauseMiddleware:
    """When `demo_paused` is enabled, return HTTP 503 maintenance JSON for interactive routes."""

    def __init__(self, app: ASGIApp, *, paused: bool) -> None:
        self.app = app
        self.paused = paused

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self.paused or scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if any(path == p or path.startswith(p + "/") for p in _DEMO_PAUSED_PREFIXES):
            await _send_json_error(
                send,
                503,
                _DEMO_PAUSED_BODY,
                extra_headers=[(b"retry-after", b"300")],
            )
            return
        await self.app(scope, receive, send)
