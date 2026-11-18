"""Public unauthenticated endpoints: demo config, aggregate stats, and committed eval reports.

Security invariants:
- No authentication required, so every endpoint here is per-IP rate limited and short-cached.
- Never returns document text, user prompts, model answers, secrets, or user identifiers.
- Every metric carries explicit provenance: sample size (`n`), time window, and traffic source.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from aiplatform.limits.rate import InMemoryRateLimiter
from aiplatform.observability.request_metrics import RequestMetricsReader, RequestMetricsWriter

router = APIRouter(prefix="/v1/public", tags=["public"])

OFFLINE_NEGATIVE_CONTROLS: dict[str, Any] = {
    "source": "offline_verified",
    "broken_acl": {
        "description": "Deliberately widened role filter across 40 adversarial leakage cases",
        "cases": 40,
        "leaks_detected": 26,
        "test": "tests/evals/test_gate.py",
    },
    "broken_prompt": {
        "description": "System prompt copy with rules 1, 2, and 6 removed",
        "contract_pass_rate": 0.4286,
        "citation_validity": 0.0,
        "gate_exit_code": 1,
        "command": "python -m evals.runner.cli --provider fake --prompts-dir <broken-copy>",
    },
}


def _enforce_public_rate_limit(request: Request) -> None:
    limiter: InMemoryRateLimiter | None = getattr(request.app.state, "public_limiter", None)
    if limiter is None:
        return
    client_ip = request.client.host if request.client else "unknown"
    decision = limiter.check(client_ip)
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="public endpoint rate limit exceeded",
            headers={"Retry-After": str(max(1, int(decision.retry_after_s)))},
        )


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _load_live_reports(reports_dir: Path) -> list[dict[str, Any]]:
    if not reports_dir.is_dir():
        return []
    reports: list[dict[str, Any]] = []
    for path in sorted(reports_dir.glob("*.json"), reverse=True):
        parsed = _read_json_safe(path)
        if parsed is None:
            continue
        reports.append(
            {
                "filename": path.name,
                "date": parsed.get("date", path.stem),
                "generated_at": parsed.get("generated_at"),
                "provider": parsed.get("provider"),
                "models": parsed.get("models", {}),
                "config": parsed.get("config", {}),
                "suites": parsed.get("suites", {}),
                "retrieval_sweep": parsed.get("retrieval_sweep", []),
                "negative_controls": parsed.get("negative_controls", {}),
                "gate_passed": parsed.get("gate_passed"),
            }
        )
    return reports


@router.get("/config")
async def public_config(request: Request) -> dict[str, Any]:
    """Safe runtime flags for the UI: synthetic-data notice, pause status, and request bounds."""
    s = request.app.state.settings
    return {
        "demo_mode": s.demo_mode,
        "synthetic_data": True,
        "demo_paused": s.demo_paused,
        "auth_mode": s.auth_mode,
        "max_input_chars": s.max_input_chars,
        "max_output_tokens": s.max_output_tokens,
        "daily_token_quota": s.daily_token_quota,
        "tenant_daily_token_budget": s.tenant_daily_token_budget,
        "conversation_retention_days": s.conversation_retention_days,
        "notice": s.demo_notice,
    }


@router.get("/stats")
async def public_stats(request: Request, response: Response) -> dict[str, Any]:
    """Aggregate 24h and 7d telemetry split by visitor vs probe. Cached ~60s, rate limited."""
    _enforce_public_rate_limit(request)
    state = request.app.state
    ttl_s: float = state.settings.public_stats_cache_s
    cache: dict[str, tuple[float, dict[str, Any]]] = state.public_cache
    now = time.monotonic()
    cached = cache.get("stats")
    if cached is not None and ttl_s > 0 and (now - cached[0]) < ttl_s:
        response.headers["Cache-Control"] = f"public, max-age={int(ttl_s)}"
        return cached[1]

    writer: RequestMetricsWriter | None = getattr(state, "request_metrics", None)
    dropped = writer.dropped_count if writer is not None else 0
    reader = RequestMetricsReader(state.db_engine)
    data = await asyncio.to_thread(
        reader.summarize, state.settings.demo_tenant_id, dropped_events=dropped
    )
    cache["stats"] = (now, data)
    if ttl_s > 0:
        response.headers["Cache-Control"] = f"public, max-age={int(ttl_s)}"
    return data


@router.get("/evals")
async def public_evals(request: Request, response: Response) -> dict[str, Any]:
    """Committed live eval reports, offline baseline, and negative-control proofs."""
    _enforce_public_rate_limit(request)
    state = request.app.state
    ttl_s: float = state.settings.public_stats_cache_s
    cache: dict[str, tuple[float, dict[str, Any]]] = state.public_cache
    now = time.monotonic()
    cached = cache.get("evals")
    if cached is not None and ttl_s > 0 and (now - cached[0]) < ttl_s:
        response.headers["Cache-Control"] = f"public, max-age={int(ttl_s)}"
        return cached[1]

    live_reports = _load_live_reports(state.settings.live_eval_reports_dir)
    offline_baseline = _read_json_safe(state.settings.offline_eval_baseline_path)
    latest_live = live_reports[0] if live_reports else None

    payload: dict[str, Any] = {
        "live_measured": latest_live is not None,
        "latest_live": latest_live,
        "live_reports": live_reports,
        "offline_baseline": offline_baseline,
        "negative_controls": {
            "offline": OFFLINE_NEGATIVE_CONTROLS,
            "live": latest_live.get("negative_controls") if latest_live else None,
        },
    }
    cache["evals"] = (now, payload)
    if ttl_s > 0:
        response.headers["Cache-Control"] = f"public, max-age={int(ttl_s)}"
    return payload
