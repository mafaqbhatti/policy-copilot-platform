"""Cost estimation from a config price table. Costs are ESTIMATES, never billing data."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from aiplatform.gateway.types import Usage


class ModelPrice(BaseModel):
    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)


class PriceTable(BaseModel):
    """Maps model id -> price (USD per 1M tokens). Loaded from config, never hardcoded."""

    prices: dict[str, ModelPrice] = Field(default_factory=dict)

    @classmethod
    def from_file(cls, path: Path) -> PriceTable:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate({"prices": raw.get("prices", {})})

    def estimate(self, model: str, usage: Usage) -> float | None:
        """Return an estimated USD cost, or None when the model has no configured price."""
        price = self.prices.get(model)
        if price is None:
            return None
        return (
            usage.prompt_tokens * price.input_per_mtok
            + usage.completion_tokens * price.output_per_mtok
        ) / 1_000_000
