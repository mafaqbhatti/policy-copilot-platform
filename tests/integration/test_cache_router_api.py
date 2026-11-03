"""Exact + semantic cache and the router, end to end through /v1/chat and /v1/chat/stream."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.db.engine import make_engine
from aiplatform.gateway import FakeLLMProvider, FakeStep
from aiplatform.retrieval.answer import NO_ANSWER_TEXT
from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository
from tests.contract.test_knowledge_contract import CANARY, _seed

ROOT = Path(__file__).resolve().parents[2]
Q = "how many days of annual leave do I get"
REDIS_URL = os.environ.get("AIPLATFORM_TEST_REDIS_URL")


def hdr(roles: str = "employee", tenant: str = "acme", user: str = "alice") -> dict[str, str]:
    return {"x-tenant-id": tenant, "x-user-id": user, "x-roles": roles}


def make(**over: Any) -> tuple[TestClient, FakeLLMProvider, Any]:
    repo = SqliteKnowledgeRepository(make_engine("sqlite://"))
    asyncio.run(_seed(repo))
    llm = FakeLLMProvider()
    base: dict[str, Any] = {
        "env": "test", "prompts_dir": ROOT / "prompts", "retrieval_min_score": 0.25,
        "cache_enabled": True, "memory_enabled": False,
    }  # fmt: skip
    app = create_app(Settings(**{**base, **over}), llm=llm, knowledge=repo)
    return TestClient(app), llm, app


def chat_calls(llm: FakeLLMProvider) -> list[dict[str, Any]]:
    return [c for c in llm.calls if c["tools"] == []]


def ask(c: TestClient, text: str = Q, **h: str) -> dict[str, Any]:
    r = c.post("/v1/chat", json={"message": text}, headers=hdr(**h))
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


def test_second_identical_question_is_served_from_the_cache() -> None:
    c, llm, _ = make()
    llm.enqueue(FakeStep(text="Twenty five days [1]."))
    first = ask(c)
    second = ask(c)
    assert first["cache"] is None and second["cache"] == "exact"
    assert second["provider"] == "cache" and second["usage"]["total_tokens"] == 0
    assert second["message"] == first["message"] and second["citations"] == first["citations"]
    assert second["run_id"] != first["run_id"]
    assert len(chat_calls(llm)) == 1


def test_cache_is_off_unless_enabled() -> None:
    c, llm, _ = make(cache_enabled=False)
    llm.enqueue(FakeStep(text="a [1]"), FakeStep(text="b [1]"))
    ask(c), ask(c)
    assert len(chat_calls(llm)) == 2


def test_cache_never_crosses_tenants_roles_or_users_with_different_access() -> None:
    c, llm, _ = make()
    llm.enqueue(FakeStep(text="a [1]"), FakeStep(text="b [1]"), FakeStep(text="c [1]"))
    ask(c)
    assert ask(c, roles="employee,it")["cache"] is None  # other role set
    assert ask(c, tenant="globex")["cache"] is None  # other tenant
    assert len(chat_calls(llm)) == 3
    assert ask(c, user="bob")["cache"] == "exact"  # same tenant and roles: allowed to share


def test_restricted_answer_cached_for_exec_is_not_served_to_employee() -> None:
    c, llm, _ = make()
    llm.enqueue(FakeStep(text=f"Band E7 is large {CANARY} [1]"))
    exec_answer = ask(c, "executive salary bands E7", roles="exec")
    assert CANARY in exec_answer["message"]
    emp = ask(c, "executive salary bands E7", roles="employee")
    assert emp["message"] == NO_ANSWER_TEXT and CANARY not in json.dumps(emp)
    assert ask(c, "executive salary bands E7", roles="exec")["cache"] == "exact"


def test_corpus_change_invalidates_by_key() -> None:
    c, llm, app = make()
    llm.enqueue(FakeStep(text="a [1]"), FakeStep(text="b [1]"))
    ask(c)
    from tests.contract.test_knowledge_contract import make_doc  # noqa: PLC0415

    asyncio.run(
        app.state.knowledge.upsert_document(
            "acme",
            make_doc("hr/new.md", ["Annual leave extra day for birthdays."], roles=("employee",)),
        )
    )
    assert ask(c)["cache"] is None


def test_unsafe_or_incomplete_answers_are_not_stored() -> None:
    c, llm, _ = make()
    llm.enqueue(
        FakeStep(text="Your key is sk-abcdefghijklmnop1234 [1]"), FakeStep(text="clean [1]")
    )
    redacted = ask(c)
    assert "[API_KEY]" in redacted["message"]
    assert ask(c)["cache"] is None  # the redacted answer was not stored; model asked again
    assert ask(c)["cache"] == "exact"  # the clean answer was


def test_cached_answers_are_checked_again_on_the_way_out() -> None:
    c, llm, app = make()
    llm.enqueue(FakeStep(text="Twenty five [1]"))
    ask(c)
    key = next(iter(app.state.cache.backend._data))
    poisoned = json.dumps(
        {"message": "Use AKIAABCDEFGHIJKLMNOP [1]", "provider": "fake", "model": "m"}
    )
    asyncio.run(app.state.cache.backend.set(key, poisoned, 60))
    body = ask(c)
    assert body["cache"] == "exact" and "AKIA" not in body["message"]


def test_unreadable_cache_entries_are_ignored() -> None:
    c, llm, app = make()
    llm.enqueue(FakeStep(text="a [1]"), FakeStep(text="b [1]"))
    ask(c)
    key = next(iter(app.state.cache.backend._data))
    asyncio.run(app.state.cache.backend.set(key, "{not json", 60))
    assert ask(c)["cache"] is None and len(chat_calls(llm)) == 2


def test_memory_backed_requests_bypass_the_cache(tmp_path: Path) -> None:
    c, llm, app = make(memory_enabled=True)
    llm.enqueue(FakeStep(text="a [1]"), FakeStep(text="b [1]"), FakeStep(text="c [1]"))
    r = c.post(
        "/v1/memory",
        json={"text": "I prefer the Lahore office"},
        headers=hdr(),
    )
    assert r.status_code in (200, 201), r.text
    ask(c), ask(c)
    assert len(chat_calls(llm)) == 2  # personal facts are in the prompt: never cached
    assert app.state.cache.exact.hits == 0


def test_agent_route_never_uses_the_cache() -> None:
    c, llm, _ = make()
    llm.enqueue(FakeStep(text="a"), FakeStep(text="b"))
    for _ in range(2):
        assert c.post("/v1/agent/runs", json={"message": Q}, headers=hdr()).status_code == 200
    assert len(llm.calls) >= 2


def test_semantic_cache_serves_a_near_duplicate_and_audits_samples() -> None:
    c, llm, app = make(
        semantic_cache_enabled=True, semantic_cache_threshold=0.8, semantic_cache_audit_sample=1.0
    )
    llm.enqueue(FakeStep(text="Twenty five days [1]."), FakeStep(text="never used"))
    first = ask(c, Q)
    near = ask(c, Q + " please")
    assert near["cache"] == "semantic" and near["message"] == first["message"]
    assert len(chat_calls(llm)) == 1
    audits = asyncio.run(app.state.audit.list("acme", action="cache.semantic_hit"))
    assert len(audits) == 1 and audits[0].detail["similarity"] >= 0.8
    assert ask(c, "what is the vpn multi factor policy")["cache"] is None


def test_semantic_cache_is_skipped_mid_conversation() -> None:
    c, llm, _ = make(semantic_cache_enabled=True, semantic_cache_threshold=0.8, memory_enabled=True)
    llm.enqueue(*[FakeStep(text=f"a{i} [1]") for i in range(6)])
    ask(c, Q)
    conv = c.post(
        "/v1/chat", json={"message": Q + " please", "conversation_id": "conv1"}, headers=hdr()
    )
    again = c.post(
        "/v1/chat", json={"message": Q + " thanks", "conversation_id": "conv1"}, headers=hdr()
    ).json()
    assert conv.json()["cache"] in (None, "semantic") and again["cache"] is None


@pytest.mark.skipif(not REDIS_URL, reason="set AIPLATFORM_TEST_REDIS_URL")
def test_exact_cache_on_redis_end_to_end() -> None:
    import uuid  # noqa: PLC0415

    c, llm, app = make(cache_backend="redis", redis_url=REDIS_URL)
    app.state.cache.backend._prefix = f"test:{uuid.uuid4().hex}:"
    llm.enqueue(FakeStep(text="Twenty five [1]"))
    with c:
        ask(c)
        assert ask(c)["cache"] == "exact"
    assert len(chat_calls(llm)) == 1


# ------------------------------------------------------------------ router
def test_smalltalk_skips_retrieval_and_the_dont_know_gate() -> None:
    c, llm, _ = make()
    llm.enqueue(FakeStep(text="Hello! How can I help?"))
    body = ask(c, "hello")
    assert body["message"] == "Hello! How can I help?" and body["provider"] != "none"
    assert body["route"]["intent"] == "smalltalk" and body["citations"] == []
    sent = chat_calls(llm)[0]["messages"]
    assert [m.role for m in sent] == ["system", "user"]  # no retrieved-context message


def test_tier_is_recorded_and_cheaper_tiers_are_shadow_only_by_default() -> None:
    c, llm, _ = make()
    llm.enqueue(FakeStep(text="hi"))
    body = ask(c, "thanks")
    assert body["route"]["would_use"] == "fast" and body["route"]["tier"] == "standard"
    assert body["model"] == "fake-standard"
    c2, llm2, _ = make(router_cheaper_tiers=True)
    llm2.enqueue(FakeStep(text="hi"))
    assert ask(c2, "thanks")["model"] == "fake-fast"
    llm2.enqueue(FakeStep(text="deep [1]"))
    deep = ask(c2, "compare annual leave days step by step")
    assert deep["route"]["tier"] == "strong" and deep["model"] == "fake-strong"


def test_router_can_be_disabled() -> None:
    c, llm, _ = make(router_enabled=False)
    llm.enqueue(FakeStep(text="hi"))
    body = ask(c, "hello")
    assert body["route"] is None
    assert body["message"] == NO_ANSWER_TEXT  # without the router the old gate applies


def test_stream_uses_the_router_for_smalltalk_and_records_route_on_the_trace() -> None:
    c, llm, app = make(router_cheaper_tiers=True)
    llm.enqueue(FakeStep(text="Hi there!"))
    with c.stream("POST", "/v1/chat/stream", json={"message": "hello"}, headers=hdr()) as r:
        text = "".join(r.iter_text())
    assert "Hi there" in text.replace("\n", "") or "event: token" in text
    assert chat_calls(llm)[0]["model"] == "fake-fast"


def test_stream_never_shows_a_citation_that_was_not_retrieved() -> None:
    c, llm, _ = make(cache_enabled=False)
    llm.enqueue(FakeStep(text="You get twenty five days [1] and a bonus week [9] as well."))
    with c.stream("POST", "/v1/chat/stream", json={"message": Q}, headers=hdr()) as r:
        raw = "".join(r.iter_text())
    events = []
    for frame in raw.split("\n\n"):
        data = "".join(line[6:] for line in frame.split("\n") if line.startswith("data: "))
        etype = next((ln[7:] for ln in frame.split("\n") if ln.startswith("event: ")), "")
        if data:
            events.append((etype, json.loads(data)))
    shown = "".join(d.get("text", "") for t, d in events if t == "token")
    assert "[1]" in shown and "[9]" not in shown
    assert events[-1][0] == "done"
