from __future__ import annotations

from sqlalchemy.engine import Engine

from aiplatform.config import Settings
from aiplatform.db.engine import make_engine_from_settings
from aiplatform.db.schema import metadata
from aiplatform.limits.quota import InMemoryQuotaStore, QuotaStore, SqlQuotaStore
from aiplatform.limits.rate import InMemoryRateLimiter
from aiplatform.limits.service import LimitsService


def build_limits(
    settings: Settings, quota: QuotaStore | None = None, *, engine: Engine | None = None
) -> LimitsService:
    if quota is None:
        if settings.use_sql_quota():
            eng = engine or make_engine_from_settings(settings)
            if eng.dialect.name == "sqlite":
                metadata.create_all(eng)
            quota = SqlQuotaStore(eng)
        else:
            quota = InMemoryQuotaStore()
    return LimitsService(
        InMemoryRateLimiter(settings.rate_limit_per_min, settings.rate_limit_burst),
        InMemoryRateLimiter(settings.tenant_rate_limit_per_min, settings.tenant_rate_limit_burst),
        quota,
        daily_token_quota=settings.daily_token_quota,
        tenant_daily_token_budget=settings.tenant_daily_token_budget,
    )
