"""One contract suite that every LLMClient adapter must pass.

The fake adapter runs by default. The litellm adapter is parametrized behind the `live`
marker and needs real credentials plus AIPLATFORM_MODEL_STANDARD / AIPLATFORM_EMBEDDING_MODEL.
"""

from __future__ import annotations

import os

import pytest

from aiplatform.gateway import (
    ChatParams,
    FakeLLMProvider,
    LLMChunk,
    LLMClient,
    Message,
)


def _make_fake() -> tuple[LLMClient, str, str]:
    return FakeLLMProvider(), "fake-standard", "fake-embedding"


def _make_litellm() -> tuple[LLMClient, str, str]:
    from aiplatform.gateway.litellm_adapter import LiteLLMClient

    model = os.environ.get("AIPLATFORM_MODEL_STANDARD")
    emb = os.environ.get("AIPLATFORM_EMBEDDING_MODEL")
    if not model or not emb:
        pytest.skip("AIPLATFORM_MODEL_STANDARD / AIPLATFORM_EMBEDDING_MODEL not set")
    return LiteLLMClient(), model, emb


@pytest.fixture(
    params=[
        pytest.param("fake", id="fake"),
        pytest.param("litellm", id="litellm", marks=pytest.mark.live),
    ]
)
def adapter(request: pytest.FixtureRequest) -> tuple[LLMClient, str, str]:
    return _make_fake() if request.param == "fake" else _make_litellm()


async def test_chat_returns_normalized_response(adapter: tuple[LLMClient, str, str]) -> None:
    client, model, _ = adapter
    resp = await client.chat(
        [Message(role="user", content="Say hello")],
        params=ChatParams(model=model, timeout_s=30, max_tokens=64),
    )
    assert resp.message.role == "assistant"
    assert resp.provider == client.name
    assert resp.model == model
    assert resp.request_id
    assert resp.finish_reason in {"stop", "length", "tool_calls", "content_filter"}
    assert resp.latency_ms >= 0
    assert resp.usage.prompt_tokens >= 0 and resp.usage.completion_tokens >= 0


async def test_request_id_is_propagated(adapter: tuple[LLMClient, str, str]) -> None:
    client, model, _ = adapter
    resp = await client.chat(
        [Message(role="user", content="hi")],
        params=ChatParams(model=model, request_id="req-contract-1", max_tokens=16),
    )
    if client.name == "fake":
        assert resp.request_id == "req-contract-1"
    else:
        assert resp.request_id


async def test_stream_yields_chunks_and_terminates(adapter: tuple[LLMClient, str, str]) -> None:
    client, model, _ = adapter
    stream = await client.chat(
        [Message(role="user", content="Count to three")],
        stream=True,
        params=ChatParams(model=model, max_tokens=64),
    )
    chunks: list[LLMChunk] = [c async for c in stream]
    assert chunks, "stream produced no chunks"
    assert all(c.provider == client.name and c.model == model for c in chunks)
    assert any(c.finish_reason is not None for c in chunks)


async def test_embed_returns_one_vector_per_input(adapter: tuple[LLMClient, str, str]) -> None:
    client, _, emb_model = adapter
    result = await client.embed(["alpha", "beta", "gamma"], model=emb_model)
    assert len(result.vectors) == 3
    assert len({len(v) for v in result.vectors}) == 1
    assert result.model == emb_model
    assert result.provider == client.name
