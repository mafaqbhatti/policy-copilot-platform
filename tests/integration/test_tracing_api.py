"""Layer 12: one trace per request with a span per layer; no raw text in span attributes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider, FakeStep
from tests.integration.agent_helpers import (
    ALICE,
    IVY,
    call,
    client,
    db_url,
    decide,
    make_app,
    seed,
    tool_step,
)
from tests.integration.agent_helpers import run as agent_run
from tests.integration.test_rag_api import headers as rag_headers

ROOT = Path(__file__).resolve().parents[2]
H = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


def names(app: Any) -> list[str]:
    return [s.name for s in app.state.obs.finished_spans()]


def test_chat_request_is_one_trace_with_a_span_per_layer() -> None:
    import asyncio

    from aiplatform.db.engine import make_engine
    from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository
    from tests.contract.test_knowledge_contract import _seed

    repo = SqliteKnowledgeRepository(make_engine("sqlite://"))
    asyncio.run(_seed(repo))
    llm = FakeLLMProvider([FakeStep(text="Twenty five days [1].")])
    settings = Settings(
        env="test", prompts_dir=ROOT / "prompts", router_enabled=True, cache_enabled=True
    )
    app = create_app(settings, llm=llm, knowledge=repo)
    c = TestClient(app)
    r = c.post(
        "/v1/chat",
        json={"message": "how many days of annual leave do I get"},
        headers=rag_headers(),
    )
    assert r.status_code == 200
    spans = app.state.obs.finished_spans()
    got = {s.name for s in spans}
    for layer in [
        "http.request",
        "guardrail.input",
        "memory.prepare",
        "router.decide",
        "rag.retrieve",
        "cache.lookup",
        "llm.chat",
        "guardrail.output",
    ]:
        assert layer in got, f"missing span {layer}; have {sorted(got)}"
    assert len({s.context.trace_id for s in spans}) == 1  # one trace for the request
    root = next(s for s in spans if s.name == "http.request")
    assert (
        root.attributes["http.route"] == "/v1/chat" and root.attributes["http.status_code"] == 200
    )
    assert all(s.parent is not None for s in spans if s.name != "http.request")


def test_stream_request_has_http_turn_and_llm_spans_in_one_trace() -> None:
    llm = FakeLLMProvider([FakeStep(text="a b c")])
    app = create_app(Settings(env="test", prompts_dir=ROOT / "prompts"), llm=llm)
    with TestClient(app).stream("POST", "/v1/chat/stream", json={"message": "hi"}, headers=H) as r:
        "".join(r.iter_text())
    spans = app.state.obs.finished_spans()
    assert {"http.request", "chat.turn", "llm.stream"} <= {s.name for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1


async def test_agent_run_and_approval_are_traced(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    llm = FakeLLMProvider(
        [
            tool_step(call("tickets_get", ticket_id="T-1")),
            tool_step(call("tickets_close", "c2", ticket_id="T-1")),
            FakeStep(text="done"),
        ]
    )
    app = make_app(url, llm)
    async with client(app) as c:
        out = await agent_run(c, ALICE, "close it")
        await decide(c, IVY, out["approval"])
    got = set(names(app))
    assert {"agent.run", "agent.llm", "tool.invoke", "approval.decide", "agent.resume"} <= got


def test_span_attributes_never_hold_the_user_text_or_secrets() -> None:
    secret = "my card is 4111 1111 1111 1111 and password=hunter2"
    llm = FakeLLMProvider([FakeStep(text="ok")])
    app = create_app(Settings(env="test", prompts_dir=ROOT / "prompts"), llm=llm)
    TestClient(app).post("/v1/chat", json={"message": secret}, headers=H)
    blob = " ".join(
        str(v) for s in app.state.obs.finished_spans() for v in (s.attributes or {}).values()
    )
    assert "4111" not in blob and "hunter2" not in blob
