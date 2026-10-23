"""SSE transport: heartbeats, backpressure, and cancellation on client disconnect.

The event generator runs in its own task and feeds a bounded queue (backpressure: a full queue
suspends the producer). When the consumer is closed or cancelled (client disconnect), the
producer task is cancelled and awaited, so the upstream call is cancelled and the turn runner's
`finally` persistence completes before this generator finishes.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from aiplatform.agent.events import HEARTBEAT_FRAME, Event, to_sse
from aiplatform.observability.logging import get_logger

log = get_logger("sse")

_DONE = object()


async def sse_frames(
    events: AsyncIterator[Event],
    *,
    heartbeat_s: float,
    queue_size: int,
    write_timeout_s: float,
) -> AsyncIterator[str]:
    queue: asyncio.Queue[object] = asyncio.Queue(maxsize=queue_size)

    async def produce() -> None:
        try:
            async for event in events:
                try:
                    await asyncio.wait_for(queue.put(event), timeout=write_timeout_s)
                except TimeoutError:
                    # Consumer stopped draining: treat as a dead client and stop upstream work.
                    log.warning("slow client; cancelling run", extra={"event": "slow_client"})
                    break
        except Exception:
            log.exception("event producer failed", extra={"event": "producer_failed"})
        finally:
            aclose = getattr(events, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(BaseException):
                    await aclose()
        # Reached on normal end, slow-client break or handled failure (not on cancellation).
        # The sentinel must not be dropped when the queue is full: wait for room, boundedly.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(queue.put(_DONE), timeout=write_timeout_s)

    task = asyncio.create_task(produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
            except TimeoutError:
                yield HEARTBEAT_FRAME
                continue
            if item is _DONE:
                break
            yield to_sse(item)  # type: ignore[arg-type]
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
