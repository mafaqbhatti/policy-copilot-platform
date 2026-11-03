"""Layer 11 acceptance: fault injection through FakeLLMProvider (no network, no real sleeping)."""

from __future__ import annotations

import random

import pytest

from aiplatform.gateway import ChatParams, FakeLLMProvider, FakeStep, Message
from aiplatform.gateway.types import (
    LLMBadRequestError,
    LLMChunk,
    LLMStreamInterrupted,
    LLMUnavailableError,
)
from aiplatform.resilience import (
    BreakerRegistry,
    CircuitBreaker,
    ResilienceStats,
    ResilientLLMClient,
    RetryPolicy,
)
from aiplatform.resilience.retry import backoff_delay

MSGS = [Message(role="user", content="hello")]
PRIMARY, BACKUP = "m-primary", "m-backup"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(
    fake: FakeLLMProvider,
    *,
    attempts: int = 3,
    chain: tuple[str, ...] = (BACKUP,),
    deadline: float = 60.0,
    threshold: int = 5,
    clock: Clock | None = None,
) -> tuple[ResilientLLMClient, Clock, ResilienceStats]:
    clock = clock or Clock()
    stats = ResilienceStats()
    client = ResilientLLMClient(
        fake,
        policy=RetryPolicy(
            max_attempts=attempts, base_delay_s=1.0, max_delay_s=4.0, total_deadline_s=deadline
        ),
        breakers=BreakerRegistry(threshold, 30.0, 1, clock=clock),
        chains={PRIMARY: chain},
        stats=stats,
        sleep=clock.sleep,
        rng=random.Random(7),  # noqa: S311
        clock=clock,
    )
    return client, clock, stats


def params() -> ChatParams:
    return ChatParams(model=PRIMARY, timeout_s=10.0, request_id="t1")


async def collect(client: ResilientLLMClient) -> list[LLMChunk]:
    stream = await client.chat(MSGS, stream=True, params=params())
    return [c async for c in stream]


def text_of(chunks: list[LLMChunk]) -> str:
    return "".join(c.delta_text or "" for c in chunks)


# --- retries ---------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["timeout", "rate_limit", "server_error"])
async def test_transient_failure_is_retried_on_the_same_model(kind: str) -> None:
    fake = FakeLLMProvider([FakeStep(fail=kind), FakeStep(text="ok")])  # type: ignore[arg-type]
    client, clock, stats = make(fake)
    resp = await client.chat(MSGS, params=params())
    assert resp.message.content == "ok" and resp.model == PRIMARY
    assert [c["model"] for c in fake.calls] == [PRIMARY, PRIMARY]
    assert len(clock.sleeps) == 1 and stats.total("retry") == 1 and stats.total("fallback") == 0


async def test_bad_request_is_never_retried_or_failed_over() -> None:
    fake = FakeLLMProvider([FakeStep(fail="bad_request"), FakeStep(text="never")])
    client, clock, _ = make(fake)
    with pytest.raises(LLMBadRequestError):
        await client.chat(MSGS, params=params())
    assert len(fake.calls) == 1 and clock.sleeps == []


async def test_retry_after_is_honoured_as_a_floor() -> None:
    fake = FakeLLMProvider([FakeStep(fail="rate_limit", retry_after_s=3.5), FakeStep(text="ok")])
    client, clock, _ = make(fake)
    await client.chat(MSGS, params=params())
    assert clock.sleeps[0] >= 3.5


async def test_retry_after_longer_than_the_deadline_moves_on_instead_of_waiting() -> None:
    fake = FakeLLMProvider([FakeStep(fail="rate_limit", retry_after_s=500)])
    fake.enqueue_for(BACKUP, FakeStep(text="from backup"))
    client, clock, _ = make(fake, deadline=20.0)
    resp = await client.chat(MSGS, params=params())
    assert resp.model == BACKUP and clock.sleeps == []


def test_backoff_is_exponential_capped_and_jittered() -> None:
    policy = RetryPolicy(max_attempts=6, base_delay_s=1.0, max_delay_s=4.0, total_deadline_s=60)
    rng = random.Random(1)  # noqa: S311
    for attempt, ceiling in [(0, 1.0), (1, 2.0), (2, 4.0), (5, 4.0)]:
        delays = [backoff_delay(policy, attempt, rng) for _ in range(200)]
        assert max(delays) <= ceiling and min(delays) >= 0.0
        assert len({round(d, 6) for d in delays}) > 50  # actually jittered


async def test_attempts_are_capped_then_the_next_model_is_used() -> None:
    fake = FakeLLMProvider()
    fake.always_fail(PRIMARY, "server_error")
    fake.enqueue_for(BACKUP, FakeStep(text="backup answer"))
    client, _, stats = make(fake, attempts=3)
    resp = await client.chat(MSGS, params=params())
    assert resp.model == BACKUP and resp.message.content == "backup answer"
    assert [c["model"] for c in fake.calls] == [PRIMARY] * 3 + [BACKUP]
    assert stats.total("fallback") == 1


async def test_total_deadline_stops_retrying() -> None:
    fake = FakeLLMProvider()
    fake.always_fail(PRIMARY, "timeout")
    client, clock, _ = make(fake, attempts=10, chain=(), deadline=5.0)
    with pytest.raises(LLMUnavailableError):
        await client.chat(MSGS, params=params())
    assert clock.now <= 5.0 and len(fake.calls) < 10


# --- all providers down ------------------------------------------------------------------------
async def test_all_providers_down_raises_unavailable() -> None:
    fake = FakeLLMProvider()
    fake.always_fail(PRIMARY, "server_error")
    fake.always_fail(BACKUP, "timeout")
    client, _, stats = make(fake, attempts=2)
    with pytest.raises(LLMUnavailableError):
        await client.chat(MSGS, params=params())
    assert stats.total("unavailable") == 1


async def test_all_providers_down_on_a_stream_raises_unavailable_before_any_text() -> None:
    fake = FakeLLMProvider()
    fake.always_fail(PRIMARY, "server_error")
    fake.always_fail(BACKUP, "server_error")
    client, _, _ = make(fake, attempts=2)
    got: list[LLMChunk] = []
    with pytest.raises(LLMUnavailableError):
        stream = await client.chat(MSGS, stream=True, params=params())
        async for chunk in stream:
            got.append(chunk)
    assert got == []


# --- circuit breaker ---------------------------------------------------------------------------
def test_breaker_closed_open_half_open_cycle() -> None:
    clock = Clock()
    b = CircuitBreaker(failure_threshold=2, open_s=10.0, half_open_max=1, clock=clock)
    assert b.state == "closed" and b.allow()
    b.record_failure()
    assert b.state == "closed"
    b.record_failure()
    assert b.state == "open" and not b.allow()
    clock.now += 10.0
    assert b.state == "half_open"
    assert b.allow() and not b.allow()  # only one probe at a time
    b.record_failure()  # probe fails: open again for a full window
    assert b.state == "open"
    clock.now += 10.0
    assert b.allow()
    b.record_success()
    assert b.state == "closed" and b.allow()


async def test_open_breaker_skips_the_model_without_calling_it() -> None:
    fake = FakeLLMProvider()
    fake.always_fail(PRIMARY, "server_error")
    client, clock, stats = make(fake, attempts=1, threshold=2)
    for _ in range(2):
        await client.chat(MSGS, params=params())  # falls over to the default fake reply
    before = sum(1 for c in fake.calls if c["model"] == PRIMARY)
    resp = await client.chat(MSGS, params=params())
    assert resp.model == BACKUP
    assert sum(1 for c in fake.calls if c["model"] == PRIMARY) == before  # not called again
    assert stats.total("breaker_skip") >= 1
    clock.now += 31.0  # half-open: one probe goes through to the primary again
    fake.enqueue_for(PRIMARY, FakeStep(text="recovered"))
    fake._model_scripts[PRIMARY].clear()
    fake.enqueue_for(PRIMARY, FakeStep(text="recovered"))
    resp = await client.chat(MSGS, params=params())
    assert resp.model == PRIMARY and client.breakers.states()["fake:" + PRIMARY] == "closed"


# --- streaming ---------------------------------------------------------------------------------
async def test_failure_before_the_first_token_fails_over_transparently() -> None:
    fake = FakeLLMProvider([FakeStep(fail="server_error")])
    fake.always_fail(PRIMARY, "server_error")
    fake.enqueue_for(BACKUP, FakeStep(text="hello from backup"))
    client, _, stats = make(fake, attempts=2)
    chunks = await collect(client)
    assert text_of(chunks) == "hello from backup"
    assert {c.model for c in chunks} == {BACKUP}
    assert stats.total("fallback") == 1


async def test_cut_mid_stream_is_an_error_and_never_spliced_with_another_model() -> None:
    fake = FakeLLMProvider()
    fake.enqueue_for(
        PRIMARY, FakeStep(text="one two three four", fail="server_error", fail_after_chunks=2)
    )
    fake.enqueue_for(BACKUP, FakeStep(text="BACKUP TEXT"))
    client, _, stats = make(fake)
    seen: list[str] = []
    with pytest.raises(LLMStreamInterrupted):
        stream = await client.chat(MSGS, stream=True, params=params())
        async for chunk in stream:
            seen.append(chunk.delta_text or "")
    assert "".join(seen) == "one two "
    assert [c["model"] for c in fake.calls] == [PRIMARY]  # backup was never contacted
    assert stats.total("stream_cut") == 1


async def test_cut_after_zero_chunks_counts_as_before_first_token() -> None:
    fake = FakeLLMProvider()
    fake.enqueue_for(PRIMARY, FakeStep(text="a b", fail="server_error", fail_after_chunks=0))
    fake.enqueue_for(BACKUP, FakeStep(text="clean"))
    client, _, _ = make(fake, attempts=1)
    assert text_of(await collect(client)) == "clean"


async def test_stream_bad_request_is_not_retried() -> None:
    fake = FakeLLMProvider([FakeStep(fail="bad_request")])
    client, _, _ = make(fake)
    with pytest.raises(LLMBadRequestError):
        await collect(client)
    assert len(fake.calls) == 1


# --- embeddings --------------------------------------------------------------------------------
async def test_embeddings_retry_but_do_not_fail_over() -> None:
    class Flaky(FakeLLMProvider):
        n = 0

        async def embed(self, texts, *, model, timeout_s=30.0):  # type: ignore[no-untyped-def]
            self.n += 1
            if self.n < 3:
                from aiplatform.gateway.types import LLMServerError

                raise LLMServerError("boom", provider="fake", model=model)
            return await super().embed(texts, model=model, timeout_s=timeout_s)

    fake = Flaky()
    client, _, _ = make(fake)
    resp = await client.embed(["x"], model="emb")
    assert fake.n == 3 and len(resp.vectors) == 1
