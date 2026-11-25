"""Local end-to-end verification of the M6 live kit scripts against the real FastAPI app."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from scripts.loadtest_live import run_live_loadtest
from scripts.render_readme_metrics import END_MARKER, START_MARKER, render_readme
from scripts.smoke_live import run_smoke_suite

from aiplatform.bootstrap import build_app
from aiplatform.cli import seed_demo
from aiplatform.config import Settings

ROOT = Path(__file__).resolve().parents[2]


async def test_smoke_live_and_loadtest_against_real_local_app(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'livekit.sqlite3').as_posix()}"
    cfg = Settings(
        env="test",
        db_url=db_url,
        prompts_dir=ROOT / "prompts",
        llm_provider="demo",
        cors_origins="https://demo.vercel.app",
        retrieval_min_score=0.10,
    )
    await seed_demo(cfg, ROOT / "evals" / "corpus")
    app = build_app(cfg)

    def sb_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "permission denied"})

    with (
        TestClient(app) as client,
        httpx.Client(transport=httpx.MockTransport(sb_handler)) as sb_client,
    ):
        checks = run_smoke_suite(
            "http://testserver",
            vercel_origin="https://demo.vercel.app",
            auth_mode="dev_header",
            supabase_url="https://demo.supabase.co",
            supabase_anon_key="anon-key",
            api_client=client,
            supabase_client=sb_client,
        )
        assert len(checks) == 11
        failures = [c for c in checks if not c.passed]
        assert not failures, f"smoke checks failed: {failures}"

        report, out_path = run_live_loadtest(
            "http://testserver",
            requests_count=4,
            concurrency=2,
            auth_mode="dev_header",
            out_dir=tmp_path / "metrics",
            api_client=client,
        )
        assert out_path.exists()
        assert report["error_count"] == 0
        assert report["requests_succeeded"] == 4
        assert report["traffic_source"] == "probe"
        assert report["cold_start_ms"] >= 0.0
        assert report["latency_ms"]["p50"] is not None

    app.state.db_engine.dispose()


def test_render_readme_metrics_handles_missing_and_present_json_files(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text(
        f"# Title\n\n{START_MARKER}\nold\n{END_MARKER}\n\nFooter\n",
        encoding="utf-8",
    )
    empty_live = tmp_path / "live"
    empty_metrics = tmp_path / "metrics"

    # Missing live eval and loadtest JSON -> writes "Not yet measured"
    out1 = render_readme(
        readme,
        offline_baseline_path=ROOT / "evals" / "baselines" / "offline.json",
        live_eval_dir=empty_live,
        loadtest_dir=empty_metrics,
    )
    assert "Not yet measured" in out1
    assert "0 leaks" in out1

    # Add real JSON files -> renderer pulls values strictly from JSON
    empty_live.mkdir(parents=True)
    (empty_live / "2026-12-18.json").write_text(
        json.dumps(
            {
                "date": "2026-12-18",
                "models": {"standard": "model-x", "embedding": "emb-y"},
                "suites": {
                    "rag": {"recall@5": 0.98, "citation_validity": 1.0},
                    "leakage": {"leak_count": 0},
                },
                "negative_controls": {"broken_acl_leak_count": 26},
            }
        ),
        encoding="utf-8",
    )
    empty_metrics.mkdir(parents=True)
    (empty_metrics / "loadtest_2026-12-18.json").write_text(
        json.dumps(
            {
                "date": "2026-12-18",
                "cold_start_ms": 420.5,
                "latency_ms": {"p50": 180.0, "p95": 310.0, "p99": 390.0},
                "error_count": 0,
                "requests_succeeded": 12,
            }
        ),
        encoding="utf-8",
    )
    out2 = render_readme(
        readme,
        offline_baseline_path=ROOT / "evals" / "baselines" / "offline.json",
        live_eval_dir=empty_live,
        loadtest_dir=empty_metrics,
    )
    assert "Not yet measured" not in out2
    assert "model-x" in out2
    assert "420.5 ms" in out2
    assert "310.0 ms" in out2
