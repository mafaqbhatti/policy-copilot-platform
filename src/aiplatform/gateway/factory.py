"""Build an LLMClient from settings. Switching provider is a config change only."""

from __future__ import annotations

from aiplatform.config import ConfigError, Settings
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.fake import FakeLLMProvider
from aiplatform.gateway.pricing import PriceTable


def load_price_table(settings: Settings) -> PriceTable | None:
    if settings.price_table_path is None:
        return None
    if not settings.price_table_path.exists():
        raise ConfigError(f"price_table_path does not exist: {settings.price_table_path}")
    return PriceTable.from_file(settings.price_table_path)


def build_llm_client(settings: Settings) -> LLMClient:
    prices = load_price_table(settings)
    if settings.llm_provider == "fake":
        return FakeLLMProvider(price_table=prices)
    if settings.llm_provider == "demo":
        from aiplatform.gateway.demo import DemoLLMProvider

        return DemoLLMProvider(price_table=prices)
    from aiplatform.gateway.litellm_adapter import LiteLLMClient

    return LiteLLMClient(price_table=prices, embedding_dim=settings.embedding_dim)


def build_resilient_client(settings: Settings, inner: LLMClient | None = None) -> LLMClient:
    """Wrap the provider client with retries, breakers and the fallback chains from settings."""
    base = inner or build_llm_client(settings)
    if not settings.resilience_enabled:
        return base
    from aiplatform.resilience import BreakerRegistry, ResilientLLMClient, RetryPolicy

    return ResilientLLMClient(
        base,
        policy=RetryPolicy(
            max_attempts=settings.retry_max_attempts,
            base_delay_s=settings.retry_base_delay_s,
            max_delay_s=settings.retry_max_delay_s,
            total_deadline_s=settings.retry_total_deadline_s,
        ),
        breakers=BreakerRegistry(
            settings.breaker_failure_threshold,
            settings.breaker_open_s,
            settings.breaker_half_open_max,
        ),
        chains=settings.fallback_chains(),
    )
