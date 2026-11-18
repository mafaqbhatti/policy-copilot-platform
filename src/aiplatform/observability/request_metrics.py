"""Bounded async `request_metrics` writer and aggregate-only reader for `/v1/public/stats`.

Privacy & reliability invariants:
- No user message text, model output text, or user_id is ever stored in `request_metrics`.
- `traffic_source` ("visitor" | "probe") is derived strictly from the authenticated RequestContext
  (`ctx.is_probe`), never from any client-supplied HTTP header.
- Writes flow through a bounded `asyncio.Queue`. When saturated, new events are dropped immediately
  (`put_nowait`) and counted (`dropped_count`), so metric persistence can never stall API latency.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.engine import engine_guard
from aiplatform.db.postgres_ddl import APP_ROLE
from aiplatform.db.schema import metadata, request_metrics
from aiplatform.observability.logging import get_logger

log = get_logger("request_metrics")

TrafficSource = Literal["visitor", "probe"]


@dataclass(frozen=True)
class RequestMetricEvent:
    tenant_id: str
    route: str
    status: int
    latency_ms: float
    traffic_source: TrafficSource = "visitor"
    ttft_ms: float | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_estimate_usd: float | None = None
    cache_hit: bool = False
    model: str = ""
    fallback_used: bool = False
    guardrail_action: str = "allow"
    refusal: bool = False
    tool_call: bool = False
    approval_wait_s: float | None = None
    ts: datetime = field(default_factory=lambda: datetime.now(UTC))
    metric_id: str = field(default_factory=lambda: uuid.uuid4().hex)


def _bind_tenant(conn: Connection, tenant_id: str, app_role: str | None) -> None:
    if conn.dialect.name != "postgresql":
        return
    if app_role:
        conn.execute(sa.text(f"SET LOCAL ROLE {app_role}"))
    conn.execute(sa.text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})


def _insert_event(engine: Engine, event: RequestMetricEvent, app_role: str | None) -> None:
    with engine_guard(engine), engine.begin() as conn:
        _bind_tenant(conn, event.tenant_id, app_role)
        conn.execute(
            sa.insert(request_metrics).values(
                tenant_id=event.tenant_id,
                metric_id=event.metric_id,
                ts=event.ts,
                route=event.route[:64],
                status=event.status,
                latency_ms=float(event.latency_ms),
                ttft_ms=None if event.ttft_ms is None else float(event.ttft_ms),
                tokens_in=max(int(event.tokens_in), 0),
                tokens_out=max(int(event.tokens_out), 0),
                cost_estimate_usd=event.cost_estimate_usd,
                cache_hit=bool(event.cache_hit),
                model=event.model[:128],
                fallback_used=bool(event.fallback_used),
                guardrail_action=event.guardrail_action[:32],
                refusal=bool(event.refusal),
                tool_call=bool(event.tool_call),
                approval_wait_s=event.approval_wait_s,
                traffic_source=event.traffic_source,
            )
        )


class RequestMetricsWriter:
    """Bounded async queue draining `RequestMetricEvent` rows into SQLite or PostgreSQL."""

    def __init__(
        self,
        engine: Engine,
        *,
        maxsize: int = 256,
        app_role: str | None = APP_ROLE,
        auto_start: bool = True,
    ) -> None:
        self.engine = engine
        self._app_role = app_role
        self._maxsize = max(1, maxsize)
        self._auto_start = auto_start
        self._queue: asyncio.Queue[RequestMetricEvent] = asyncio.Queue(maxsize=self._maxsize)
        self._task: asyncio.Task[None] | None = None
        self.dropped_count: int = 0
        self.written_count: int = 0
        self.error_count: int = 0
        if engine.dialect.name == "sqlite":
            metadata.create_all(engine)

    @property
    def queued(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._worker(), name="request-metrics-writer")

    def enqueue(self, event: RequestMetricEvent) -> bool:
        """Non-blocking enqueue. Returns False and increments `dropped_count` when saturated."""
        if self._auto_start:
            self.start()
        try:
            self._queue.put_nowait(event)
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            return False

    async def flush(self, timeout_s: float = 5.0) -> None:
        """Drain all queued events to the database (for graceful shutdown and tests)."""
        if self._task is not None and not self._task.done():
            try:
                await asyncio.wait_for(self._queue.join(), timeout=timeout_s)
            except TimeoutError:
                log.warning("request metrics flush timed out", extra={"queued": self.queued})
            return
        while not self._queue.empty():
            event = self._queue.get_nowait()
            try:
                await asyncio.to_thread(_insert_event, self.engine, event, self._app_role)
                self.written_count += 1
            except Exception:
                self.error_count += 1
                log.warning("request metric write failed")
            finally:
                self._queue.task_done()

    async def aclose(self, timeout_s: float = 5.0) -> None:
        await self.flush(timeout_s=timeout_s)
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _worker(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                await asyncio.to_thread(_insert_event, self.engine, event, self._app_role)
                self.written_count += 1
            except Exception:
                self.error_count += 1
                log.warning("request metric write failed")
            finally:
                self._queue.task_done()


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 2)
    weight = rank - low
    return round(ordered[low] * (1.0 - weight) + ordered[high] * weight, 2)


def _summarize_rows(rows: list[Any], *, window: str, traffic_source: str) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {
            "window": window,
            "traffic_source": traffic_source,
            "n": 0,
            "error_rate": None,
            "latency_ms": {"p50": None, "p95": None, "p99": None},
            "ttft_ms": {"n": 0, "p50": None, "p95": None},
            "estimated_cost_per_request_usd": None,
            "cost_is_estimate": True,
            "cache_hit_rate": None,
            "fallback_rate": None,
            "guardrail_actions": {},
            "approvals": {"count": 0, "median_wait_s": None},
            "idk_rate": None,
        }

    latencies = [float(r.latency_ms) for r in rows]
    ttfts = [float(r.ttft_ms) for r in rows if r.ttft_ms is not None]
    costs = [float(r.cost_estimate_usd) for r in rows if r.cost_estimate_usd is not None]
    errors = sum(1 for r in rows if int(r.status) >= 500)
    cache_hits = sum(1 for r in rows if bool(r.cache_hit))
    fallbacks = sum(1 for r in rows if bool(r.fallback_used))
    refusals = sum(1 for r in rows if bool(r.refusal))
    guards = Counter(
        str(r.guardrail_action)
        for r in rows
        if r.guardrail_action and str(r.guardrail_action) != "allow"
    )
    approval_waits = [float(r.approval_wait_s) for r in rows if r.approval_wait_s is not None]

    return {
        "window": window,
        "traffic_source": traffic_source,
        "n": n,
        "error_rate": round(errors / n, 4),
        "latency_ms": {
            "p50": _percentile(latencies, 50),
            "p95": _percentile(latencies, 95),
            "p99": _percentile(latencies, 99),
        },
        "ttft_ms": {
            "n": len(ttfts),
            "p50": _percentile(ttfts, 50),
            "p95": _percentile(ttfts, 95),
        },
        "estimated_cost_per_request_usd": (round(sum(costs) / len(costs), 6) if costs else None),
        "cost_is_estimate": True,
        "cache_hit_rate": round(cache_hits / n, 4),
        "fallback_rate": round(fallbacks / n, 4),
        "guardrail_actions": dict(sorted(guards.items())),
        "approvals": {
            "count": len(approval_waits),
            "median_wait_s": _percentile(approval_waits, 50),
        },
        "idk_rate": round(refusals / n, 4),
    }


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RequestMetricsReader:
    """Aggregate-only query helper backing `GET /v1/public/stats`."""

    def __init__(self, engine: Engine, *, app_role: str | None = APP_ROLE) -> None:
        self.engine = engine
        self._app_role = app_role
        if engine.dialect.name == "sqlite":
            metadata.create_all(engine)

    def summarize(
        self,
        tenant_id: str,
        *,
        now: datetime | None = None,
        dropped_events: int = 0,
    ) -> dict[str, Any]:
        ref_now = _ensure_utc(now or datetime.now(UTC))
        cutoff_7d = ref_now - timedelta(days=7)
        cutoff_24h = ref_now - timedelta(hours=24)

        with engine_guard(self.engine), self.engine.begin() as conn:
            _bind_tenant(conn, tenant_id, self._app_role)
            rows = list(
                conn.execute(
                    sa.select(request_metrics).where(
                        request_metrics.c.tenant_id == tenant_id,
                        request_metrics.c.ts >= cutoff_7d,
                    )
                ).all()
            )

        rows_24h = [r for r in rows if _ensure_utc(r.ts) >= cutoff_24h]

        def _by_source(bucket: list[Any], window: str) -> dict[str, Any]:
            return {
                "visitor": _summarize_rows(
                    [r for r in bucket if r.traffic_source == "visitor"],
                    window=window,
                    traffic_source="visitor",
                ),
                "probe": _summarize_rows(
                    [r for r in bucket if r.traffic_source == "probe"],
                    window=window,
                    traffic_source="probe",
                ),
            }

        return {
            "generated_at": ref_now.isoformat(),
            "cost_is_estimate": True,
            "dropped_events": dropped_events,
            "windows": {
                "24h": _by_source(rows_24h, "24h"),
                "7d": _by_source(rows, "7d"),
            },
        }
