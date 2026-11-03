from __future__ import annotations

from aiplatform.config import Settings
from aiplatform.limits.quota import InMemoryQuotaStore, QuotaStore
from aiplatform.limits.rate import InMemoryRateLimiter
from aiplatform.limits.service import LimitsService


def build_limits(settings: Settings, quota: QuotaStore | None = None) -> LimitsService:
    return LimitsService(
        InMemoryRateLimiter(settings.rate_limit_per_min, settings.rate_limit_burst),
        InMemoryRateLimiter(settings.tenant_rate_limit_per_min, settings.tenant_rate_limit_burst),
        quota or InMemoryQuotaStore(),
        daily_token_quota=settings.daily_token_quota,
        tenant_daily_token_budget=settings.tenant_daily_token_budget,
    )
