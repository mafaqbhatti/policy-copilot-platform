"""Layer 04 tests: event ordering, retract flow, mid-stream failure, cancellation, SSE transport."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest

from aiplatform.agent.events import (
    DoneEvent,
    ErrorEvent,
    Event,
    RetractEvent,
    TokenEvent,
    ToolCallEvent,
)
from aiplatform.agent.run_store import InMemoryRunStore
from aiplatform.agent.stream import GenerationStream
from aiplatform.agent.turn import TurnRunner
from aiplatform.api.context import RequestContext
from aiplatform.api.sse import sse_frames
from aiplatform.gateway import ChatParams, FakeLLMProvider, FakeStep, Message, ToolCall
from aiplatform.gateway.pricing import ModelPrice, PriceTable
from aiplatform.gateway.types import LLMChunk, ToolCallDelta, ToolSpec
from aiplatform.guardrails.base import AllowAllGuard, OutputGuard, PatternOutputGuard, PatternRule
from aiplatform.observability.tracing import Observability
from aiplatform.observability.usage import InMemoryUsageRecorder

CTX = RequestContext(
    tenant_id="acme", user_id="alice", roles=frozenset({"employee"}), trace_id="t1"
)
PARAMS = ChatParams(model="fake-standard", timeout_s=5)
MSGS = [Message(role="user", content="hi")]
SECRET_GUARD = PatternOutputGuard(
    [PatternRule(rule_id="secret.key", pattern=r"sk-[A-Za-z0-9]{8,}")]
)


class Rig:
    def __init__(
        self,
        llm: Any,
        *,
        mode: str = "sliding_window",
        holdback: int = 2,
        guard: OutputGuard | None = None,
    ) -> None:
        self.llm = llm
        self.obs = Observability()
        self.runs = InMemoryRunStore()
        self.usage = InMemoryUsageRecorder()
        prices = PriceTable(
            prices={"fake-standard": ModelPrice(input_per_mtok=1, output_per_mtok=2)}
        )
        self.runner = TurnRunner(
            GenerationStream(
                llm,
                guard or AllowAllGuard(),
                self.obs,
                mode=mode,
                holdback_chunks=holdback,
                retract_message="WITHDRAWN",
                price_table=prices,
            ),
            self.runs,
            self.usage,
            self.obs,
        )

    def stream(self, tools: Sequence[ToolSpec] | None = None) -> AsyncIterator[Event]:
        return self.runner.stream(CTX, "conv1", MSGS, tools, PARAMS)

    async def collect(self) -> list[Event]:
        return [e async for e in self.stream()]

    async def only_run(self) -> Any:
        runs = list(self.runs._runs.values())
        assert len(runs) == 1
        return runs[0]


def types(events: Sequence[Event]) -> list[str]:
    return [e.type for e in events]


def text_of(events: Sequence[Event]) -> str:
    out = ""
    for e in events:
        if isinstance(e, TokenEvent):
            out += e.text
        elif isinstance(e, RetractEvent):
            out = e.replacement_text
    return out


# ----------------------------------------------------------------- ordering
async def test_event_order_tokens_then_done_with_usage_and_run_id() -> None:
    rig = Rig(
        FakeLLMProvider(
            [FakeStep(text="one two three four five six", prompt_tokens=10, completion_tokens=6)]
        )
    )
    events = await rig.collect()
    assert set(types(events[:-1])) == {"token"}
    done = events[-1]
    assert isinstance(done, DoneEvent)
    assert done.status == "completed"
    assert done.usage.total_tokens == 16
    assert done.usage.cost_estimate_usd == pytest.approx((10 * 1 + 6 * 2) / 1_000_000)
    assert all(e.run_id == done.run_id for e in events)
    seqs = [e.seq for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert text_of(events) == "one two three four five six"


async def test_done_implies_run_persisted_and_usage_recorded() -> None:
    rig = Rig(FakeLLMProvider([FakeStep(text="hello there world")]))
    events = await rig.collect()
    record = await rig.only_run()
    assert events[-1].type == "done"
    assert record.state == "completed" and record.complete is True
    assert record.assistant_text == "hello there world"
    assert rig.usage.totals("acme").requests == 1
    assert rig.usage.totals("other-tenant").requests == 0


async def test_tool_calls_follow_text_and_are_assembled() -> None:
    call = ToolCall(id="c1", name="tickets.list", arguments={"status": "open"})
    rig = Rig(FakeLLMProvider([FakeStep(text="Looking.", tool_calls=[call])]))
    events = await rig.collect()
    kinds = types(events)
    assert kinds.index("tool_call") > max(i for i, k in enumerate(kinds) if k == "token")
    tool_event = next(e for e in events if isinstance(e, ToolCallEvent))
    assert tool_event.tool == "tickets.list" and tool_event.arguments == {"status": "open"}


class _BadToolLLM:
    name = "bad"

    async def chat(
        self, messages: Any, tools: Any = None, *, stream: bool = False, params: Any
    ) -> Any:
        async def gen() -> AsyncIterator[LLMChunk]:
            yield LLMChunk(
                tool_call_deltas=[
                    ToolCallDelta(index=0, id="c", name="t", arguments_fragment="{not json")
                ],
                provider="bad",
                model="m",
                request_id="r",
            )
            yield LLMChunk(finish_reason="tool_calls", provider="bad", model="m", request_id="r")

        return gen()

    async def embed(self, texts: Any, *, model: str, timeout_s: float = 30.0) -> Any:
        raise NotImplementedError


async def test_invalid_tool_arguments_become_error_not_call() -> None:
    rig = Rig(_BadToolLLM())
    events = await rig.collect()
    assert "tool_call" not in types(events)
    err = next(e for e in events if isinstance(e, ErrorEvent))
    assert err.code == "invalid_tool_arguments"
    assert events[-1].type == "done" and events[-1].status == "error"  # type: ignore[union-attr]


# ------------------------------------------------------------ retract flow
LEAKY = ["Here ", "is ", "the ", "answer. ", "Also ", "the ", "key ", "sk-ABCDEFGH12345 ", "ok"]


async def test_late_violation_emits_retract_and_persists_replacement_only() -> None:
    rig = Rig(FakeLLMProvider([FakeStep(chunks=LEAKY)]), holdback=2, guard=SECRET_GUARD)
    events = await rig.collect()
    kinds = types(events)
    assert "retract" in kinds
    assert kinds.index("retract") > kinds.index("token")  # some text was already sent
    retract = next(e for e in events if isinstance(e, RetractEvent))
    assert retract.reason == "secret.key" and retract.replacement_text == "WITHDRAWN"
    assert text_of(events) == "WITHDRAWN"
    record = await rig.only_run()
    assert record.state == "blocked"
    assert record.assistant_text == "WITHDRAWN"
    assert "sk-" not in record.assistant_text
    # the secret never reached the client in any token event
    assert all("sk-ABCDEFGH" not in e.text for e in events if isinstance(e, TokenEvent))
    assert events[-1].status == "blocked"  # type: ignore[union-attr]


async def test_violation_still_inside_hold_window_needs_no_retract() -> None:
    rig = Rig(
        FakeLLMProvider([FakeStep(chunks=["sk-ABCDEFGH12345 ", "x "])]),
        holdback=5,
        guard=SECRET_GUARD,
    )
    events = await rig.collect()
    assert "retract" not in types(events)
    assert text_of(events) == "WITHDRAWN"


async def test_buffered_mode_sends_nothing_before_final_check() -> None:
    rig = Rig(FakeLLMProvider([FakeStep(chunks=LEAKY)]), mode="buffered", guard=SECRET_GUARD)
    events = await rig.collect()
    assert "retract" not in types(events)
    assert [e.text for e in events if isinstance(e, TokenEvent)] == ["WITHDRAWN"]


async def test_buffered_mode_releases_clean_text_after_check() -> None:
    rig = Rig(
        FakeLLMProvider([FakeStep(text="all clean text here")]), mode="buffered", guard=SECRET_GUARD
    )
    events = await rig.collect()
    assert text_of(events) == "all clean text here"
    assert events[-1].status == "completed"  # type: ignore[union-attr]


async def test_redaction_rewrites_held_text_without_retract() -> None:
    guard = PatternOutputGuard(
        [
            PatternRule(
                rule_id="pii.ssn",
                pattern=r"\d{3}-\d{2}-\d{4}",
                action="redact",
                replacement="[SSN]",
            )
        ]
    )
    rig = Rig(
        FakeLLMProvider([FakeStep(chunks=["id ", "123-45-6789 ", "end"])]), holdback=5, guard=guard
    )
    events = await rig.collect()
    assert "retract" not in types(events)
    assert "123-45-6789" not in text_of(events) and "[SSN]" in text_of(events)


async def test_redaction_after_text_sent_uses_retract() -> None:
    guard = PatternOutputGuard(
        [
            PatternRule(
                rule_id="pii.ssn",
                pattern=r"\d{3}-\d{2}-\d{4}",
                action="redact",
                replacement="[SSN]",
            )
        ]
    )
    chunks = ["12", "3-", "45-", "67", "89 ", "tail"]
    rig = Rig(FakeLLMProvider([FakeStep(chunks=chunks)]), holdback=1, guard=guard)
    events = await rig.collect()
    assert "123-45-6789" not in text_of(events)


# ----------------------------------------------------------------- failures
async def test_mid_stream_upstream_failure_emits_error_and_never_splices() -> None:
    fake = FakeLLMProvider(
        [
            FakeStep(
                chunks=["a ", "b ", "c ", "d ", "e "], fail="server_error", fail_after_chunks=4
            ),
            FakeStep(text="SPLICED FALLBACK TEXT"),
        ]
    )
    rig = Rig(fake, holdback=1)
    events = await rig.collect()
    kinds = types(events)
    assert "error" in kinds and kinds[-1] == "done"
    err = next(e for e in events if isinstance(e, ErrorEvent))
    assert err.code == "stream_interrupted"
    assert "SPLICED" not in text_of(events)
    assert len(fake.calls) == 1  # no retry/fallback after tokens were streamed
    record = await rig.only_run()
    assert record.state == "error" and record.complete is False
    assert record.assistant_text == text_of(events)  # only what the client actually saw
    assert events[-1].status == "error"  # type: ignore[union-attr]


async def test_failure_before_first_token() -> None:
    rig = Rig(FakeLLMProvider([FakeStep(fail="timeout")]))
    events = await rig.collect()
    assert types(events) == ["error", "done"]
    assert events[0].code == "upstream_timeout"  # type: ignore[union-attr]
    assert "fake" not in events[0].message.lower()  # type: ignore[union-attr]


# ------------------------------------------------------------- cancellation
async def test_closing_the_stream_cancels_upstream_and_persists_partial() -> None:
    fake = FakeLLMProvider([FakeStep(chunks=[f"w{i} " for i in range(50)], delay_s=0.01)])
    rig = Rig(fake, holdback=1)
    agen = rig.stream()
    first = await agen.__anext__()
    assert first.type == "token"
    await agen.aclose()  # what a client disconnect ultimately does
    record = await rig.only_run()
    assert record.state == "cancelled" and record.complete is False
    assert fake.cancelled_streams == 1
    assert record.finished_at is not None


# ---------------------------------------------------------------- SSE layer
async def test_sse_frames_format_and_order() -> None:
    rig = Rig(FakeLLMProvider([FakeStep(text="hello sse world")]))
    frames = [
        f async for f in sse_frames(rig.stream(), heartbeat_s=5, queue_size=8, write_timeout_s=5)
    ]
    assert frames[0].startswith("event: token\ndata: {")
    assert frames[-1].startswith("event: done\n")
    assert all(f.endswith("\n\n") for f in frames)


async def test_sse_heartbeat_sent_while_model_is_slow() -> None:
    fake = FakeLLMProvider([FakeStep(chunks=["slow "], delay_s=0.25)])
    rig = Rig(fake)
    frames = [
        f async for f in sse_frames(rig.stream(), heartbeat_s=0.05, queue_size=8, write_timeout_s=5)
    ]
    assert frames.count(": ping\n\n") >= 2
    assert frames[-1].startswith("event: done")


async def test_sse_disconnect_cancels_upstream_and_persists() -> None:
    fake = FakeLLMProvider([FakeStep(chunks=[f"w{i} " for i in range(200)], delay_s=0.01)])
    rig = Rig(fake, holdback=1)
    gen = sse_frames(rig.stream(), heartbeat_s=5, queue_size=8, write_timeout_s=5)
    first = await gen.__anext__()
    assert first.startswith("event: token")
    await gen.aclose()  # client went away
    record = await rig.only_run()
    assert record.state == "cancelled"
    assert fake.cancelled_streams == 1


async def test_sse_consumer_task_cancellation_cancels_upstream() -> None:
    # delay_s=0.02 exceeds Windows asyncio's 15.625 ms timer resolution so the stream
    # is still in flight when cancelled at 0.1 s on both Linux and Windows.
    fake = FakeLLMProvider([FakeStep(chunks=[f"w{i} " for i in range(200)], delay_s=0.02)])
    rig = Rig(fake, holdback=1)

    async def consume() -> None:
        async for _ in sse_frames(rig.stream(), heartbeat_s=5, queue_size=8, write_timeout_s=5):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    record = await rig.only_run()
    assert record.state == "cancelled"
    assert fake.cancelled_streams == 1


async def test_backpressure_slow_client_is_dropped_and_run_persisted() -> None:
    fake = FakeLLMProvider([FakeStep(chunks=[f"w{i} " for i in range(100)])])
    rig = Rig(fake, holdback=1)
    gen = sse_frames(rig.stream(), heartbeat_s=5, queue_size=1, write_timeout_s=0.1)
    await gen.__anext__()  # read one frame, then stop reading (stalled client)
    await asyncio.sleep(0.5)  # producer fills the queue and times out waiting
    record = await rig.only_run()
    assert record.state == "cancelled" and record.complete is False
    await gen.aclose()
    assert fake.cancelled_streams == 1


async def test_backpressure_bounded_queue_still_delivers_everything_to_a_slow_reader() -> None:
    rig = Rig(FakeLLMProvider([FakeStep(chunks=[f"w{i} " for i in range(30)])]), holdback=1)
    out: list[str] = []
    async for frame in sse_frames(rig.stream(), heartbeat_s=5, queue_size=2, write_timeout_s=5):
        out.append(frame)
        await asyncio.sleep(0.005)
    assert out[-1].startswith("event: done")
    assert sum(1 for f in out if f.startswith("event: token")) == 30
