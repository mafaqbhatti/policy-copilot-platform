"""Authenticated context plus rate-limit and quota enforcement, as one dependency."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from aiplatform.api.context import RequestContext, current_context
from aiplatform.limits.service import LimitsService


async def limited_context(
    request: Request, ctx: Annotated[RequestContext, Depends(current_context)]
) -> RequestContext:
    limits: LimitsService | None = getattr(request.app.state, "limits", None)
    if limits is not None:
        await limits.enforce(ctx)
    return ctx
