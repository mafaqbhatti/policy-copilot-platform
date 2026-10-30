"""MCP stdio adapter for the tool layer.

The SDK client uses anyio task groups, which must be entered and exited by the same task. Request
handlers run in different tasks, so one long-lived owner task holds the client and serves calls
from a queue. If the server process dies, in-flight calls fail with ToolBackendError and the next
call starts a fresh process.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from mcp import Client, StdioServerParameters

from aiplatform.observability.logging import get_logger
from aiplatform.tools.types import ToolBackendError, ToolIdentity, ToolOutput

log = get_logger("tools.mcp")

IDENTITY_META_KEY = "aiplatform/identity"
_ERR_PREFIX = "Error executing tool "


class _NotSent(ToolBackendError):
    """The request was still queued when the server stopped: it never reached the server, so it
    is safe to retry once on a fresh process. In-flight requests are never retried."""


@dataclass
class _Request:
    name: str | None  # None means "list tools"
    arguments: dict[str, Any]
    meta: dict[str, Any] | None
    timeout_s: float
    future: asyncio.Future[Any]


def _normalize_error(name: str, text: str) -> str:
    prefix = f"{_ERR_PREFIX}{name}: "
    if text.startswith(prefix):
        return text[len(prefix) :]
    return '{"error": "tool failed"}'  # generic crash text: nothing server-internal is exposed


class McpStdioBackend:
    def __init__(self, params: StdioServerParameters, *, startup_timeout_s: float = 20.0) -> None:
        self._params = params
        self._startup_timeout_s = startup_timeout_s
        self._queue: asyncio.Queue[_Request | None] | None = None
        self._owner: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def _ensure_started(self) -> asyncio.Queue[_Request | None]:
        async with self._lock:
            if self._owner is None or self._owner.done() or self._queue is None:
                self._queue = asyncio.Queue()
                ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                self._owner = asyncio.create_task(
                    self._run(self._queue, ready), name="mcp-stdio-owner"
                )
                try:
                    await asyncio.wait_for(asyncio.shield(ready), self._startup_timeout_s)
                except Exception as exc:
                    self._owner.cancel()
                    self._owner = None
                    raise ToolBackendError("tool server failed to start") from exc
            return self._queue

    async def _run(
        self, queue: asyncio.Queue[_Request | None], ready: asyncio.Future[None]
    ) -> None:
        pending: list[_Request] = []
        try:
            async with Client(self._params) as client:
                if not ready.done():
                    ready.set_result(None)
                while True:
                    req = await queue.get()
                    if req is None:
                        return
                    pending.append(req)
                    try:
                        if req.name is None:
                            listed = await client.list_tools()
                            result: Any = [t.name for t in listed.tools]
                        else:
                            result = await client.call_tool(
                                req.name,
                                req.arguments,
                                read_timeout_seconds=req.timeout_s,
                                meta=req.meta,  # type: ignore[arg-type]
                            )
                        if not req.future.done():
                            req.future.set_result(result)
                    except Exception as exc:
                        if not req.future.done():
                            req.future.set_exception(ToolBackendError(type(exc).__name__))
                    finally:
                        pending.remove(req)
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(ToolBackendError("tool server failed to start"))
            for req in pending:
                if not req.future.done():
                    req.future.set_exception(ToolBackendError("tool server stopped"))
            for req in _drain(queue):
                if not req.future.done():
                    req.future.set_exception(_NotSent("tool server stopped before sending"))
            if isinstance(exc, asyncio.CancelledError):
                raise
            log.warning("tool server stopped", extra={"error": type(exc).__name__})

    async def _submit(self, req_factory: Any) -> Any:
        for attempt in (1, 2):
            queue = await self._ensure_started()
            future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            queue.put_nowait(req_factory(future))
            try:
                return await future
            except _NotSent:
                if attempt == 2:
                    raise ToolBackendError("tool server stopped") from None
        raise ToolBackendError("unreachable")  # pragma: no cover

    async def list_tools(self) -> list[str]:
        result = await self._submit(lambda f: _Request(None, {}, None, self._startup_timeout_s, f))
        return list(result)

    async def call(
        self, name: str, arguments: dict[str, Any], identity: ToolIdentity, *, timeout_s: float
    ) -> ToolOutput:
        meta = {
            IDENTITY_META_KEY: {
                "tenant_id": identity.tenant_id,
                "user_id": identity.user_id,
                "roles": sorted(identity.roles),
            }
        }
        result = await self._submit(lambda f: _Request(name, arguments, meta, timeout_s, f))
        text = "".join(
            getattr(block, "text", "") for block in result.content if hasattr(block, "text")
        )
        if result.is_error:
            return ToolOutput(content=_normalize_error(name, text), is_error=True)
        return ToolOutput(content=text)

    async def aclose(self) -> None:
        owner, queue = self._owner, self._queue
        self._owner = None
        if owner is None or queue is None or owner.done():
            return
        queue.put_nowait(None)
        try:
            await asyncio.wait_for(owner, 10.0)
        except (TimeoutError, asyncio.CancelledError, Exception):
            owner.cancel()
            with contextlib.suppress(BaseException):
                await owner


def _drain(queue: asyncio.Queue[_Request | None]) -> list[_Request]:
    items: list[_Request] = []
    while not queue.empty():
        item = queue.get_nowait()
        if item is not None:
            items.append(item)
    return items
