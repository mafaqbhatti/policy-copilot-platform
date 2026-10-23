from __future__ import annotations

from typing import Any

from aiplatform.agent.run_store import InMemoryRunStore
from aiplatform.agent.stream import GenerationStream
from aiplatform.agent.turn import TurnRunner
from aiplatform.api.context import RequestContext
from aiplatform.gateway import ChatParams, FakeLLMProvider, FakeStep, Message
from aiplatform.guardrails.base import AllowAllGuard
from aiplatform.observability.generations import GenerationRecord, InMemoryGenerationRecorder
from aiplatform.observability.langfuse_adapter import LangfuseGenerationRecorder
from aiplatform.observability.tracing import Observability
from aiplatform.observability.usage import InMemoryUsageRecorder

CTX = RequestContext(tenant_id="acme", user_id="alice", roles=frozenset(), trace_id="trace-1")
ATTRS = {"prompt.ids": "a,b", "prompt.versions": "1,2", "prompt.hash": "h" * 64}


def _runner(
    fake: FakeLLMProvider, rec: InMemoryGenerationRecorder, obs: Observability
) -> TurnRunner:
    gen = GenerationStream(
        fake, AllowAllGuard(), obs, mode="sliding_window", holdback_chunks=2, retract_message="x"
    )
    return TurnRunner(gen, InMemoryRunStore(), InMemoryUsageRecorder(), obs, rec)


async def _drain(runner: TurnRunner) -> None:
    params = ChatParams(model="fake-standard")
    async for _ in runner.stream(
        CTX,
        "c1",
        [Message(role="user", content="SENSITIVE USER TEXT")],
        None,
        params,
        prompt_attributes=ATTRS,
    ):
        pass


async def test_generation_record_has_prompt_version_model_tokens_latency_ttft() -> None:
    rec = InMemoryGenerationRecorder()
    obs = Observability()
    fake = FakeLLMProvider([FakeStep(text="a b c d", prompt_tokens=7, completion_tokens=4)])
    await _drain(_runner(fake, rec, obs))
    (g,) = rec.records
    assert g.model == "fake-standard" and g.provider == "fake" and g.state == "completed"
    assert (g.prompt_tokens, g.completion_tokens) == (7, 4)
    assert g.prompt_ids == "a,b" and g.prompt_versions == "1,2" and g.prompt_hash == "h" * 64
    assert g.latency_ms >= 0 and g.ttft_ms is not None
    assert "SENSITIVE" not in g.model_dump_json()  # no raw prompt or output in records


async def test_spans_per_layer_record_prompt_hash_and_never_raw_text() -> None:
    obs = Observability()
    fake = FakeLLMProvider([FakeStep(text="hello world again")])
    await _drain(_runner(fake, InMemoryGenerationRecorder(), obs))
    spans = {s.name: s for s in obs.finished_spans()}
    assert {"chat.turn", "llm.stream"} <= set(spans)
    assert spans["chat.turn"].attributes["prompt.hash"] == "h" * 64
    assert spans["chat.turn"].attributes["tenant_id"] == "acme"
    assert spans["llm.stream"].attributes["llm.state"] == "completed"
    assert "llm.ttft_ms" in spans["llm.stream"].attributes
    dump = " ".join(str(dict(s.attributes or {})) for s in obs.finished_spans())
    assert "SENSITIVE" not in dump and "hello world" not in dump
    # llm.stream is a child of chat.turn
    assert spans["llm.stream"].parent is not None
    assert spans["llm.stream"].parent.span_id == spans["chat.turn"].context.span_id


class _FakeObservation:
    def __init__(self) -> None:
        self.ended = False

    def end(self) -> None:
        self.ended = True


class _FakeLangfuseClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.observation = _FakeObservation()
        self.flushed = False

    def start_observation(self, **kwargs: Any) -> _FakeObservation:
        self.calls.append(kwargs)
        return self.observation

    def flush(self) -> None:
        self.flushed = True


def _record(**kw: Any) -> GenerationRecord:
    base: dict[str, Any] = {
        "run_id": "r1",
        "trace_id": "t1",
        "tenant_id": "acme",
        "user_id": "alice",
        "model": "m",
        "provider": "p",
        "state": "completed",
        "prompt_tokens": 5,
        "completion_tokens": 3,
        "cost_estimate_usd": 0.001,
        "latency_ms": 12.0,
        "ttft_ms": 4.0,
    }
    base.update(kw)
    return GenerationRecord(**base)


def test_langfuse_adapter_maps_record_to_a_generation_call() -> None:
    client = _FakeLangfuseClient()
    adapter = LangfuseGenerationRecorder(client)
    adapter.record(_record())
    adapter.flush()
    (call,) = client.calls
    assert call["as_type"] == "generation" and call["model"] == "m"
    assert call["usage_details"] == {"input": 5, "output": 3, "total": 8}
    assert call["cost_details"] == {"total": 0.001}
    assert call["metadata"]["cost_is_estimate"] is True and call["metadata"]["ttft_ms"] == 4.0
    assert client.observation.ended and client.flushed


def test_langfuse_adapter_marks_errors_and_swallows_failures() -> None:
    client = _FakeLangfuseClient()
    adapter = LangfuseGenerationRecorder(client)
    adapter.record(_record(state="error", error_code="upstream_timeout", cost_estimate_usd=None))
    assert client.calls[0]["level"] == "ERROR" and "cost_details" not in client.calls[0]

    class Boom:
        def start_observation(self, **kwargs: Any) -> None:
            raise RuntimeError("network down")

        def flush(self) -> None:
            raise RuntimeError("network down")

    broken = LangfuseGenerationRecorder(Boom())
    broken.record(_record())  # must not raise
    broken.flush()  # must not raise
