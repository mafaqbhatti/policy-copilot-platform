"""Tests for bounded async RequestMetricsWriter, drop counter, and RequestMetricsReader."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.db.engine import make_engine
from aiplatform.gateway import FakeLLMProvider, FakeStep
from aiplatform.observability.request_metrics import (
    RequestMetricEvent,
    RequestMetricsReader,
    RequestMetricsWriter,
)

ROOT = Path(__file__).resolve().parents[2]


async def test_bounded_writer_drops_under_overload_and_counts_drops(tmp_path: Path) -> None:
    eng = make_engine(f"sqlite:///{(tmp_path / 'rm.sqlite3').as_posix()}")
    writer = RequestMetricsWriter(eng, maxsize=2, auto_start=False)
    try:
        accepted = [
            writer.enqueue(
                RequestMetricEvent(
                    tenant_id="acme", route="/v1/chat", status=200, latency_ms=10.0 * (i + 1)
                )
            )
            for i in range(5)
        ]
        assert accepted == [True, True, False, False, False]
        assert writer.dropped_count == 3
        assert writer.queued == 2
        await writer.flush()
        assert writer.written_count == 2
        assert writer.queued == 0
    finally:
        await writer.aclose()
        eng.dispose()


async def test_reader_empty_state_and_24h_7d_window_separation(tmp_path: Path) -> None:
    eng = make_engine(f"sqlite:///{(tmp_path / 'stats.sqlite3').as_posix()}")
    writer = RequestMetricsWriter(eng, maxsize=64, auto_start=False)
    reader = RequestMetricsReader(eng)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    try:
        empty = reader.summarize("acme", now=now)
        for win in ("24h", "7d"):
            for src in ("visitor", "probe"):
                block = empty["windows"][win][src]
                assert block["n"] == 0
                assert block["error_rate"] is None
                assert block["latency_ms"] == {"p50": None, "p95": None, "p99": None}
                assert block["ttft_ms"] == {"n": 0, "p50": None, "p95": None}
                assert block["estimated_cost_per_request_usd"] is None
                assert block["idk_rate"] is None

        # Seed visitor events in 24h, visitor event 3d ago, and probe event in 24h
        writer.enqueue(
            RequestMetricEvent(
                tenant_id="acme",
                route="/v1/chat/stream",
                status=200,
                latency_ms=100.0,
                ttft_ms=25.0,
                cost_estimate_usd=0.002,
                cache_hit=False,
                guardrail_action="allow",
                refusal=False,
                traffic_source="visitor",
                ts=now - timedelta(hours=1),
            )
        )
        writer.enqueue(
            RequestMetricEvent(
                tenant_id="acme",
                route="/v1/chat",
                status=503,
                latency_ms=300.0,
                cost_estimate_usd=0.004,
                fallback_used=True,
                guardrail_action="block",
                refusal=True,
                traffic_source="visitor",
                ts=now - timedelta(hours=2),
            )
        )
        writer.enqueue(
            RequestMetricEvent(
                tenant_id="acme",
                route="/v1/approvals/{approval_id}/decision",
                status=200,
                latency_ms=50.0,
                approval_wait_s=12.5,
                traffic_source="visitor",
                ts=now - timedelta(days=3),
            )
        )
        writer.enqueue(
            RequestMetricEvent(
                tenant_id="acme",
                route="/v1/chat",
                status=200,
                latency_ms=40.0,
                cache_hit=True,
                traffic_source="probe",
                ts=now - timedelta(minutes=30),
            )
        )
        await writer.flush()

        summary = reader.summarize("acme", now=now, dropped_events=4)
        assert summary["dropped_events"] == 4
        assert summary["cost_is_estimate"] is True

        v24 = summary["windows"]["24h"]["visitor"]
        assert v24["n"] == 2
        assert v24["error_rate"] == 0.5
        assert v24["latency_ms"]["p50"] == 200.0
        assert v24["ttft_ms"]["n"] == 1
        assert v24["ttft_ms"]["p50"] == 25.0
        assert v24["fallback_rate"] == 0.5
        assert v24["idk_rate"] == 0.5
        assert v24["guardrail_actions"] == {"block": 1}

        v7 = summary["windows"]["7d"]["visitor"]
        assert v7["n"] == 3
        assert v7["approvals"] == {"count": 1, "median_wait_s": 12.5}

        p24 = summary["windows"]["24h"]["probe"]
        assert p24["n"] == 1
        assert p24["cache_hit_rate"] == 1.0
    finally:
        await writer.aclose()
        eng.dispose()


def test_traffic_source_comes_from_authenticated_persona_not_client_header(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'persona.sqlite3').as_posix()}"
    app = create_app(
        Settings(env="test", db_url=db_url, prompts_dir=ROOT / "prompts"),
        llm=FakeLLMProvider([FakeStep(text="v-reply"), FakeStep(text="p-reply")]),
    )
    with TestClient(app) as client:
        # Spoofed header as ordinary employee must still be recorded as "visitor"
        r1 = client.post(
            "/v1/chat",
            json={"message": "hello"},
            headers={
                "x-tenant-id": "acme",
                "x-user-id": "alice",
                "x-roles": "employee",
                "x-traffic-source": "probe",
            },
        )
        assert r1.status_code == 200

        # Authenticated probe persona recorded as "probe"
        r2 = client.post(
            "/v1/chat",
            json={"message": "hello probe"},
            headers={
                "x-tenant-id": "acme",
                "x-user-id": "probe-user",
                "x-roles": "employee,probe",
            },
        )
        assert r2.status_code == 200

    summary = RequestMetricsReader(app.state.db_engine).summarize("acme")
    assert summary["windows"]["24h"]["visitor"]["n"] == 1
    assert summary["windows"]["24h"]["probe"]["n"] == 1
    app.state.db_engine.dispose()
