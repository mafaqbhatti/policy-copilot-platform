"""Public unauthenticated endpoints: demo disclosure & safe config (no secrets or PII)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/v1/public", tags=["public"])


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
