"""Tests for GET /v1/public/stats and /v1/public/evals (shape, empty state, limits, no PII)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider, FakeStep

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    return Settings(
        env="test",
        db_url=f"sqlite:///{(tmp_path / 'pub.sqlite3').as_posix()}",
        prompts_dir=ROOT / "prompts",
        live_eval_reports_dir=tmp_path / "live_evals",
        offline_eval_baseline_path=ROOT / "evals" / "baselines" / "offline.json",
        **overrides,  # type: ignore[arg-type]
    )


def test_public_stats_empty_state_returns_zero_and_nulls(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), llm=FakeLLMProvider())
    with TestClient(app) as client:
        resp = client.get("/v1/public/stats")
        assert resp.status_code == 200
        assert "max-age=60" in resp.headers.get("cache-control", "")
        data = resp.json()
        assert data["cost_is_estimate"] is True
        for window in ("24h", "7d"):
            for source in ("visitor", "probe"):
                b = data["windows"][window][source]
                assert b["n"] == 0
                assert b["window"] == window
                assert b["traffic_source"] == source
                assert b["error_rate"] is None
                assert b["latency_ms"] == {"p50": None, "p95": None, "p99": None}
                assert b["ttft_ms"] == {"n": 0, "p50": None, "p95": None}
                assert b["estimated_cost_per_request_usd"] is None
                assert b["cache_hit_rate"] is None
                assert b["fallback_rate"] is None
                assert b["idk_rate"] is None
                assert b["approvals"] == {"count": 0, "median_wait_s": None}
    app.state.db_engine.dispose()


def test_public_stats_populated_exposes_no_user_ids_or_content(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path, public_stats_cache_s=0.0),
        llm=FakeLLMProvider([FakeStep(text="Answer mentioning SECRET-CONTENT-XYZ")]),
    )
    with TestClient(app) as client:
        r = client.post(
            "/v1/chat",
            json={"message": "My email is alice.private@example.com and secret is TOPSECRET-999"},
            headers={
                "x-tenant-id": "acme",
                "x-user-id": "user-uuid-private-1234",
                "x-roles": "employee",
            },
        )
        assert r.status_code == 200

    # After context exit, lifespan flushed request_metrics; query via a fresh app instance (restart)
    app.state.db_engine.dispose()
    app2 = create_app(_settings(tmp_path, public_stats_cache_s=0.0), llm=FakeLLMProvider())
    client2 = TestClient(app2)
    stats = client2.get("/v1/public/stats")
    assert stats.status_code == 200
    raw = stats.text
    assert "alice.private@example.com" not in raw
    assert "TOPSECRET-999" not in raw
    assert "SECRET-CONTENT-XYZ" not in raw
    assert "user-uuid-private-1234" not in raw

    body = stats.json()
    assert body["windows"]["24h"]["visitor"]["n"] == 1
    assert body["windows"]["24h"]["probe"]["n"] == 0
    assert body["windows"]["24h"]["visitor"]["latency_ms"]["p50"] is not None
    app2.state.db_engine.dispose()


def test_public_stats_rate_limited(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path, public_rate_limit_per_min=60.0, public_rate_limit_burst=2),
        llm=FakeLLMProvider(),
    )
    client = TestClient(app)
    assert client.get("/v1/public/stats").status_code == 200
    assert client.get("/v1/public/stats").status_code == 200
    limited = client.get("/v1/public/stats")
    assert limited.status_code == 429
    assert "retry-after" in limited.headers
    app.state.db_engine.dispose()


def test_public_evals_empty_live_then_committed_live_report(tmp_path: Path) -> None:
    cfg = _settings(tmp_path, public_stats_cache_s=0.0)
    app = create_app(cfg, llm=FakeLLMProvider())
    client = TestClient(app)

    empty = client.get("/v1/public/evals")
    assert empty.status_code == 200
    body = empty.json()
    assert body["live_measured"] is False
    assert body["latest_live"] is None
    assert body["live_reports"] == []
    assert body["offline_baseline"]["metrics"]["leakage"]["leak_count"] == 0.0
    assert body["negative_controls"]["offline"]["broken_acl"]["leaks_detected"] == 26

    # Commit a live report JSON and confirm it is served with negative controls
    live_dir = tmp_path / "live_evals"
    live_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "date": "2026-12-18",
        "generated_at": "2026-12-18T10:00:00+00:00",
        "provider": "litellm",
        "models": {"standard": "model-std-test", "embedding": "emb-test", "embedding_dim": 1536},
        "config": {"min_score": 0.35},
        "suites": {"leakage": {"leak_count": 0.0}, "rag": {"recall@5": 0.98}},
        "retrieval_sweep": [{"min_score": 0.35, "answer_correctness": 0.92}],
        "negative_controls": {"broken_acl_leak_count": 26, "broken_acl_cases": 40},
        "gate_passed": True,
    }
    (live_dir / "2026-12-18.json").write_text(json.dumps(report), encoding="utf-8")

    filled = client.get("/v1/public/evals")
    assert filled.status_code == 200
    fbody = filled.json()
    assert fbody["live_measured"] is True
    assert fbody["latest_live"]["date"] == "2026-12-18"
    assert fbody["latest_live"]["models"]["standard"] == "model-std-test"
    assert fbody["negative_controls"]["live"]["broken_acl_leak_count"] == 26
    app.state.db_engine.dispose()
