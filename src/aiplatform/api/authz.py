"""Policy enforcement for API routes: deny by default, denials are audited."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from aiplatform.api.context import RequestContext
from aiplatform.observability.logging import get_logger
from aiplatform.policy.audit import AuditLog
from aiplatform.policy.engine import PolicyEngine

log = get_logger("authz")


async def authorize(state: Any, ctx: RequestContext, action: str, resource: str = "*") -> None:
    policy: PolicyEngine = state.policy
    decision = policy.decide(ctx.roles, action)
    if decision.allowed:
        return
    audit: AuditLog | None = getattr(state, "audit", None)
    if audit is not None:
        try:
            await audit.append(
                tenant_id=ctx.tenant_id,
                actor_id=ctx.user_id,
                actor_roles=ctx.roles,
                action=action,
                resource=resource,
                decision="deny",
                rule_id=decision.rule_id,
                trace_id=ctx.trace_id,
                detail={"reason": decision.reason},
            )
        except Exception:
            log.exception("audit write failed for a denial")
    raise HTTPException(status_code=403, detail="forbidden")
