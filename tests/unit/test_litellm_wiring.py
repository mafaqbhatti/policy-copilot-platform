"""Unit tests for LiteLLM 3-tier wiring, fallbacks, embeddings, error mapping, and pricing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aiplatform.config import Settings
from aiplatform.gateway.factory import build_resilient_client
from aiplatform.gateway.litellm_adapter import LiteLLMClient
from aiplatform.gateway.pricing import ModelPrice, PriceTable
from aiplatform.gateway.types import (
    ChatParams,
    LLMRateLimitError,
    LLMServerError,
    LLMTimeoutError,
    Message,
)
from aiplatform.resilience import ResilientLLMClient

ROOT = Path(__file__).resolve().parents[2]


class _FakeTimeout(Exception):
    pass


class _FakeRateLimit(Exception):
    def __init__(self, msg: str, retry_after: str | None = None) -> None:
        super().__init__(msg)
        self.headers = {"Retry-After": retry_after} if retry_after is not None else {}


class _FakeServerError(Exception):
    pass


class _StubLiteLLM:
    Timeout = _FakeTimeout
    RateLimitError = _FakeRateLimit
    InternalServerError = _FakeServerError
    ServiceUnavailableError = _FakeServerError
    APIConnectionError = _FakeServerError

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.next_error: Exception | None = None

    async def acompletion(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.next_error is not None:
            err = self.next_error
            self.next_error = None
            raise err
        if kwargs.get("stream"):

            async def _gen() -> AsyncIterator[Any]:
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content="Hello ", tool_calls=None),
                            finish_reason=None,
                        )
                    ],
                    usage=None,
                )
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content="world", tool_calls=None),
                            finish_reason="stop",
                        )
                    ],
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
                )

            return _gen()
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="Cited answer [1]", tool_calls=[]),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
        )

    async def aembedding(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(
            data=[{"embedding": [0.1, 0.2, 0.3]} for _ in kwargs["input"]],
            usage=SimpleNamespace(prompt_tokens=12),
        )


def test_price_table_example_loads_cleanly() -> None:
    table = PriceTable.from_file(ROOT / "config" / "prices.example.yaml")
    assert "fake-standard" in table.prices
    assert (
        table.estimate("unlisted-model", SimpleNamespace(prompt_tokens=10, completion_tokens=5))
        is None
    )  # type: ignore[arg-type]


def test_settings_three_tiers_and_fallback_chains() -> None:
    cfg = Settings(
        env="test",
        llm_provider="litellm",
        model_fast="provider/fast-1",
        model_standard="provider/std-1",
        model_strong="provider/strong-1",
        embedding_model="provider/emb-1",
        embedding_dim=1536,
        model_fallbacks_fast="provider/fast-2, provider/fast-1",
        model_fallbacks_standard="provider/std-2, provider/std-3",
        model_fallbacks_strong="provider/strong-2",
    )
    assert cfg.model_for_tier("fast") == "provider/fast-1"
    assert cfg.model_for_tier("standard") == "provider/std-1"
    assert cfg.model_for_tier("strong") == "provider/strong-1"
    assert cfg.fallback_chains() == {
        "provider/fast-1": ["provider/fast-2"],
        "provider/std-1": ["provider/std-2", "provider/std-3"],
        "provider/strong-1": ["provider/strong-2"],
    }
    resilient = build_resilient_client(cfg, inner=LiteLLMClient(litellm_module=_StubLiteLLM()))
    assert isinstance(resilient, ResilientLLMClient)


async def test_litellm_client_chat_stream_embed_and_error_normalization() -> None:
    stub = _StubLiteLLM()
    prices = PriceTable(
        prices={"provider/std-1": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)}
    )
    client = LiteLLMClient(price_table=prices, litellm_module=stub)

    resp = await client.chat(
        [Message(role="user", content="hi")],
        params=ChatParams(model="provider/std-1", max_tokens=128),
    )
    assert resp.message.content == "Cited answer [1]"
    assert resp.cost_estimate_usd == pytest.approx((100 * 1.0 + 50 * 2.0) / 1_000_000)
    assert stub.calls[-1]["max_tokens"] == 128

    stream = await client.chat(
        [Message(role="user", content="hi")],
        stream=True,
        params=ChatParams(model="provider/std-1"),
    )
    chunks = [c async for c in stream]
    assert "".join(c.delta_text for c in chunks) == "Hello world"
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.total_tokens == 15

    emb = await client.embed(["doc a", "doc b"], model="provider/emb-1")
    assert len(emb.vectors) == 2
    assert emb.vectors[0] == [0.1, 0.2, 0.3]

    stub.next_error = _FakeRateLimit("429", retry_after="4.5")
    with pytest.raises(LLMRateLimitError) as exc_info:
        await client.chat([Message(role="user", content="x")], params=ChatParams(model="m"))
    assert exc_info.value.retry_after_s == pytest.approx(4.5)

    stub.next_error = _FakeTimeout("timed out")
    with pytest.raises(LLMTimeoutError):
        await client.chat([Message(role="user", content="x")], params=ChatParams(model="m"))

    stub.next_error = _FakeServerError("503")
    with pytest.raises(LLMServerError):
        await client.chat([Message(role="user", content="x")], params=ChatParams(model="m"))
