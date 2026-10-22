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
    from aiplatform.gateway.litellm_adapter import LiteLLMClient

    return LiteLLMClient(price_table=prices)
