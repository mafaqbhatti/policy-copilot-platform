from __future__ import annotations

import pytest

from aiplatform.gateway import ChatParams, FakeLLMProvider, FakeStep, Message, ToolCall
from aiplatform.gateway.pricing import ModelPrice, PriceTable
from aiplatform.gateway.types import (
    LLMRateLimitError,
    LLMServerError,
    LLMStreamInterrupted,
    LLMTimeoutError,
)

P = ChatParams(model="fake-standard", timeout_s=1)
USER = [Message(role="user", content="hello world")]


async def test_default_echo_is_deterministic() -> None:
    a = await FakeLLMProvider().chat(USER, params=P)
    b = await FakeLLMProvider().chat(USER, params=P)
    assert a.message.content == b.message.content == "FAKE: hello world"


async def test_scripted_reply_and_tool_call() -> None:
    call = ToolCall(id="c1", name="tickets.list", arguments={"status": "open"})
    fake = FakeLLMProvider([FakeStep(tool_calls=[call]), FakeStep(text="done")])
    first = await fake.chat(USER, params=P)
    assert first.finish_reason == "tool_calls"
    assert first.message.tool_calls[0].name == "tickets.list"
    second = await fake.chat(USER, params=P)
    assert second.message.content == "done"


@pytest.mark.parametrize(
    ("kind", "exc"),
    [
        ("timeout", LLMTimeoutError),
        ("rate_limit", LLMRateLimitError),
        ("server_error", LLMServerError),
    ],
)
async def test_injected_failures(kind: str, exc: type[Exception]) -> None:
    fake = FakeLLMProvider([FakeStep(fail=kind)])  # type: ignore[arg-type]
    with pytest.raises(exc):
        await fake.chat(USER, params=P)


async def test_retry_after_is_carried() -> None:
    fake = FakeLLMProvider([FakeStep(fail="rate_limit", retry_after_s=2.5)])
    with pytest.raises(LLMRateLimitError) as info:
        await fake.chat(USER, params=P)
    assert info.value.retry_after_s == 2.5


async def test_stream_cut_mid_flight() -> None:
    fake = FakeLLMProvider(
        [FakeStep(chunks=["a ", "b ", "c "], fail="server_error", fail_after_chunks=2)]
    )
    stream = await fake.chat(USER, stream=True, params=P)
    seen: list[str] = []
    with pytest.raises(LLMStreamInterrupted):
        async for chunk in stream:
            seen.append(chunk.delta_text)
    assert seen == ["a ", "b "]


async def test_delay_exceeding_timeout_raises() -> None:
    fake = FakeLLMProvider([FakeStep(text="slow", delay_s=0.5)])
    with pytest.raises(LLMTimeoutError):
        await fake.chat(USER, params=ChatParams(model="m", timeout_s=0.05))


async def test_cost_estimate_uses_config_prices() -> None:
    table = PriceTable(
        prices={"fake-standard": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)}
    )
    fake = FakeLLMProvider(
        [FakeStep(text="x", prompt_tokens=1000, completion_tokens=500)], price_table=table
    )
    resp = await fake.chat(USER, params=P)
    assert resp.cost_estimate_usd == pytest.approx((1000 * 1.0 + 500 * 2.0) / 1_000_000)


async def test_no_price_means_no_cost() -> None:
    resp = await FakeLLMProvider().chat(USER, params=P)
    assert resp.cost_estimate_usd is None
