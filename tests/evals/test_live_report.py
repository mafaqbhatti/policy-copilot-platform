"""Tests for the dated live-eval report writer (`make eval-live`), run with --provider fake."""

from __future__ import annotations

import json
from pathlib import Path

from evals.runner.cli import SWEEP_THRESHOLDS, main


def test_live_report_writer_outputs_models_config_sweep_and_negative_controls(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "live"
    rag_out = tmp_path / "rag_latest.json"
    rc = main(
        [
            "--provider",
            "fake",
            "--live-report",
            "--include-sweep",
            "--live-report-dir",
            str(report_dir),
            "--out",
            str(rag_out),
        ]
    )
    assert rc == 0
    files = list(report_dir.glob("*.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["provider"] == "fake"
    assert data["date"] == files[0].stem
    assert set(data["models"]) >= {"fast", "standard", "strong", "embedding", "embedding_dim"}
    assert set(data["suites"]) == {"leakage", "prompt", "rag", "router", "safety", "tools"}
    assert len(data["retrieval_sweep"]) == len(SWEEP_THRESHOLDS)
    assert data["negative_controls"]["broken_acl_leak_count"] > 0
    assert data["gate_passed"] is True
