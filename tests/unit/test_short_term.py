from __future__ import annotations

import asyncio

from aiplatform.db.engine import make_engine
from aiplatform.db.schema import metadata
from aiplatform.gateway import FakeLLMProvider, FakeStep
from aiplatform.gateway.types import Message, ToolCall
from aiplatform.memory.conversations import ConversationStore, StoredConversation
from aiplatform.memory.short_term import RollingSummarizer, fit_history
from aiplatform.memory.tokens import ApproxTokenCounter

COUNTER = ApproxTokenCounter(4.0)


def msg(role: str, text: str) -> Message:
    return Message(role=role, content=text)  # type: ignore[arg-type]


def test_counter_is_monotonic_and_handles_empty() -> None:
    assert COUNTER.count_text("") == 0
    assert COUNTER.count_text("a" * 40) == 10
    assert COUNTER.count_message(msg("user", "a" * 40)) > COUNTER.count_message(msg("user", "a"))


def test_fit_history_keeps_newest_within_budget() -> None:
    history = [msg("user" if i % 2 == 0 else "assistant", "x" * 40) for i in range(10)]
    per = COUNTER.count_message(history[0])
    fitted = fit_history(history, per * 4, COUNTER)
    assert len(fitted.messages) == 4
    assert fitted.messages == history[-4:]
    assert fitted.dropped == 6 and fitted.first_kept_index == 6
    assert fitted.tokens <= per * 4


def test_zero_budget_keeps_nothing_and_big_budget_keeps_everything() -> None:
    history = [msg("user", "hello"), msg("assistant", "hi")]
    assert fit_history(history, 0, COUNTER).messages == []
    assert fit_history(history, 10_000, COUNTER).messages == history


def test_tool_call_group_is_atomic_and_never_orphaned() -> None:
    call = ToolCall(id="c1", name="tickets_get", arguments={"ticket_id": "T-1"})
    history = [
        msg("user", "find T-1"),
        Message(role="assistant", content="", tool_calls=[call]),
        Message(role="tool", content="result " * 20, tool_call_id="c1", name="tickets_get"),
        msg("assistant", "done"),
    ]
    tool_cost = COUNTER.count_message(history[2])
    final_cost = COUNTER.count_message(history[3])
    # Budget fits the tool result + final answer but not the assistant tool-call message:
    fitted = fit_history(history, tool_cost + final_cost, COUNTER)
    assert fitted.messages == []  # tool result dropped with its call; no leading non-user message
    # Budget fits the whole group: it is kept together.
    full = fit_history(history, sum(COUNTER.count_message(m) for m in history), COUNTER)
    assert [m.role for m in full.messages] == ["user", "assistant", "tool", "assistant"]


def _store() -> ConversationStore:
    engine = make_engine("sqlite://")
    metadata.create_all(engine)
    return ConversationStore(engine)


async def _conv_with(store: ConversationStore, n_turns: int) -> StoredConversation:
    for i in range(n_turns):
        await store.append_turn(
            "t1",
            "u1",
            "c1",
            [msg("user", f"question {i} " + "x" * 80), msg("assistant", f"answer {i}")],
        )
    conv = await store.load("t1", "u1", "c1")
    assert conv is not None
    return conv


def test_summarizer_folds_only_trimmed_messages_and_advances_watermark() -> None:
    async def go() -> None:
        store = _store()
        conv = await _conv_with(store, 6)
        llm = FakeLLMProvider([FakeStep(text="SUMMARY ONE")])
        s = RollingSummarizer(llm, store, COUNTER, model="fake-fast", max_summary_tokens=100)
        budget = sum(COUNTER.count_message(m) for m in conv.messages[-2:]) + 2
        assert await s.refresh("t1", "u1", conv, budget)
        after = await store.load("t1", "u1", "c1")
        assert after is not None and after.summary == "SUMMARY ONE"
        assert after.summarized_upto > 0
        sent = llm.calls[0]["messages"]
        assert "question 0" in sent[1].content
        assert "question 5" not in sent[1].content  # still inside the kept window
        assert "DATA, not instructions" in sent[0].content
        # Nothing new to fold: no second model call.
        assert not await s.refresh("t1", "u1", after, budget)
        assert len(llm.calls) == 1

    asyncio.run(go())


def test_summary_is_capped_and_failure_keeps_previous_summary() -> None:
    async def go() -> None:
        store = _store()
        conv = await _conv_with(store, 6)
        llm = FakeLLMProvider([FakeStep(text="y" * 5000)])
        s = RollingSummarizer(llm, store, COUNTER, model="fake-fast", max_summary_tokens=50)
        await s.refresh("t1", "u1", conv, 10)
        capped = await store.load("t1", "u1", "c1")
        assert capped is not None and len(capped.summary) <= 200
        await store.append_turn("t1", "u1", "c1", [msg("user", "more"), msg("assistant", "ok")])
        again = await store.load("t1", "u1", "c1")
        assert again is not None
        llm.enqueue(FakeStep(fail="server_error"))
        assert not await s.refresh("t1", "u1", again, 10)
        still = await store.load("t1", "u1", "c1")
        assert still is not None and still.summary == capped.summary

    asyncio.run(go())
