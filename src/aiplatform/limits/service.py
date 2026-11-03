"""Enforcement used by the API: 429 with Retry-After when a rate limit or quota is exceeded."""

from __future__ import annotations

from fastapi import HTTPException

from aiplatform.api.context import RequestContext
from aiplatform.limits.quota import QuotaStore, seconds_until_utc_midnight
from aiplatform.limits.rate import RateLimiter
from aiplatform.observability.logging import get_logger

log = get_logger("limits")


class LimitsService:
    def __init__(
        self,
        user_limiter: RateLimiter,
        tenant_limiter: RateLimiter,
        quota: QuotaStore,
        *,
        daily_token_quota: int,
        tenant_daily_token_budget: int = 0,
    ) -> None:
        self._tenant_budget = tenant_daily_token_budget  # 0 disables the tenant-wide cap
        self._user = user_limiter
        self._tenant = tenant_limiter
        self.quota = quota
        self._daily = daily_token_quota  # 0 disables the quota

    async def enforce(self, ctx: RequestContext) -> None:
        for name, limiter, key in (
            ("user", self._user, f"{ctx.tenant_id}:{ctx.user_id}"),
            ("tenant", self._tenant, ctx.tenant_id),
        ):
            d = limiter.check(key)
            if not d.allowed:
                log.info("rate limited", extra={"tenant_id": ctx.tenant_id, "scope": name})
                raise HTTPException(
                    status_code=429,
                    detail="rate limit exceeded",
                    headers={"Retry-After": str(max(1, int(d.retry_after_s)))},
                )
        if self._daily > 0 and await self.quota.used(ctx.tenant_id, ctx.user_id) >= self._daily:
            log.info("quota exceeded", extra={"tenant_id": ctx.tenant_id})
            raise HTTPException(
                status_code=429,
                detail="daily token quota exceeded",
                headers={"Retry-After": str(seconds_until_utc_midnight())},
            )

        if (
            self._tenant_budget > 0
            and await self.quota.tenant_used(ctx.tenant_id) >= self._tenant_budget
        ):
            log.warning("tenant budget exhausted", extra={"tenant_id": ctx.tenant_id})
            raise HTTPException(
                status_code=429,
                detail="tenant daily token budget exhausted",
                headers={"Retry-After": str(seconds_until_utc_midnight())},
            )

    async def record(self, ctx: RequestContext, tokens: int) -> None:
        try:
            await self.quota.add(ctx.tenant_id, ctx.user_id, tokens)
        except Exception:
            log.exception("quota record failed", extra={"tenant_id": ctx.tenant_id})
