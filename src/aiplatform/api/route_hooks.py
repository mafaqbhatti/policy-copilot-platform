"""Route-side router logic (layer 10)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from aiplatform.router.rules import RouteDecision, RuleRouter, features_for


class RouteOut(BaseModel):
    tier: str
    would_use: str
    rule: str
    intent: str


def decide_route(
    state: Any, text: str, *, history_messages: int, needs_tools: bool = False
) -> RouteDecision | None:
    router: RuleRouter | None = getattr(state, "router", None)
    if router is None:
        return None
    return router.route(
        features_for(text, history_messages=history_messages, needs_tools=needs_tools)
    )


def route_out(decision: RouteDecision | None) -> RouteOut | None:
    if decision is None:
        return None
    return RouteOut(
        tier=decision.tier,
        would_use=decision.would_use,
        rule=decision.rule_id,
        intent=decision.intent,
    )
