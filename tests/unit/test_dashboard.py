"""The Grafana dashboard only references metrics the app really exports."""

from __future__ import annotations

import json
import re
from pathlib import Path

from aiplatform.observability.metrics import Metrics

ROOT = Path(__file__).resolve().parents[2]


def exported_names() -> set[str]:
    m = Metrics()
    m.generation(model="m", outcome="completed", latency_s=1, ttft_s=1, prompt_tokens=1,
                 completion_tokens=1, cost_usd=0.1)  # fmt: skip
    m.http("/x", "GET", 200, 0.1)
    m.cache_lookup("miss")
    m.tool_call("t", True)
    m.approval_waited(1, "approved")
    m.on_resilience("retry", {"model": "m"})
    m.on_guardrail("input", "block")
    return set(re.findall(r"^(aiplatform_[a-z_]+?)(?:\{| )", m.render().decode(), re.M))


def test_every_metric_in_the_dashboard_exists() -> None:
    dash = json.loads((ROOT / "deploy/grafana/aiplatform.json").read_text(encoding="utf-8"))
    exported = exported_names()
    used: set[str] = set()
    for panel in dash["panels"]:
        for target in panel["targets"]:
            used |= set(re.findall(r"aiplatform_[a-z_]+", target["expr"]))
    assert used, "dashboard has no queries"
    base = {re.sub(r"_(bucket|count|sum|total)$", "", u) for u in used}
    known = {re.sub(r"_(bucket|count|sum|total|created)$", "", e) for e in exported}
    assert base <= known, f"dashboard uses unknown metrics: {base - known}"


def test_dashboard_covers_the_required_signals() -> None:
    dash = json.loads((ROOT / "deploy/grafana/aiplatform.json").read_text(encoding="utf-8"))
    titles = " ".join(p["title"].lower() for p in dash["panels"])
    for needle in ["p50", "p95", "first token", "tokens", "cost", "cache hit", "fallback",
                   "guardrail", "tool error", "approval wait"]:  # fmt: skip
        assert needle in titles, needle
