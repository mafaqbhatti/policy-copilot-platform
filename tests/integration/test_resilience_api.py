"""Layer 11 through the HTTP API: fallback, total outage, mid-stream cuts, degraded retrieval."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.db.engine import make_engine
from aiplatform.gateway import FakeLLMProvider, FakeStep
from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository
from tests.contract.test_knowledge_contract import _seed
from tests.integration.agent_helpers import ALICE, client, db_url, make_app, run, seed
from tests.integration.test_stream_api import _parse

ROOT = Path(__file__).resolve().parents[2]
H = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}
FAST_RETRY: dict[str, Any] = dict(
    retry_base_delay_s=0.0,
    retry_max_delay_s=0.0,
    retry_max_attempts=2,
    breaker_failure_threshold=50,
)


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = dict(
        env="test",
        prompts_dir=ROOT / "prompts",
        model_fallbacks_standard="fake-backup",
        router_enabled=False,
        **FAST_RETRY,
    )
    return Settings(**{**base, **kw})


def stream_events(c: TestClient, message: str = "hi") -> list[tuple[str, dict[str, Any]]]:
    with c.stream("POST", "/v1/chat/stream", json={"message": message}, headers=H) as r:
        assert r.status_code == 200
        return _parse("".join(r.iter_text()))


# --- chat -------------------------------------------------------------------------------------
def test_chat_fails_over_to_the_backup_model() -> None:
    fake = FakeLLMProvider()
    fake.always_fail("fake-standard", "server_error")
    fake.enqueue_for("fake-backup", FakeStep(text="answer from backup"))
    resp = TestClient(create_app(settings(), llm=fake)).post(
        "/v1/chat", json={"message": "hi"}, headers=H
    )
    assert resp.status_code == 200
    assert resp.json()["model"] == "fake-backup" and resp.json()["message"] == "answer from backup"


def test_chat_total_outage_gives_a_clear_503_without_provider_details() -> None:
    fake = FakeLLMProvider()
    fake.always_fail("fake-standard", "timeout")
    fake.always_fail("fake-backup", "rate_limit")
    resp = TestClient(create_app(settings(), llm=fake)).post(
        "/v1/chat", json={"message": "hi"}, headers=H
    )
    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert "temporarily unavailable" in detail and "try again" in detail.lower()
    assert "fake" not in detail.lower() and "429" not in detail


def test_chat_bad_request_is_not_retried_or_failed_over() -> None:
    fake = FakeLLMProvider([FakeStep(fail="bad_request")])
    fake.enqueue_for("fake-backup", FakeStep(text="should not be used"))
    resp = TestClient(create_app(settings(), llm=fake)).post(
        "/v1/chat", json={"message": "hi"}, headers=H
    )
    assert resp.status_code == 502 and len(fake.calls) == 1


# --- streaming --------------------------------------------------------------------------------
def test_stream_fails_over_before_the_first_token() -> None:
    fake = FakeLLMProvider()
    fake.always_fail("fake-standard", "server_error")
    fake.enqueue_for("fake-backup", FakeStep(text="backup words here"))
    events = stream_events(TestClient(create_app(settings(), llm=fake)))
    types = [t for t, _ in events]
    assert "error" not in types and types[-1] == "done"
    assert "".join(e["text"] for t, e in events if t == "token").strip() == "backup words here"


def test_stream_cut_after_tokens_is_an_error_and_backup_text_is_never_spliced() -> None:
    fake = FakeLLMProvider()
    fake.enqueue_for(
        "fake-standard",
        FakeStep(text="alpha beta gamma delta", fail="server_error", fail_after_chunks=2),
    )
    fake.enqueue_for("fake-backup", FakeStep(text="BACKUPTEXT"))
    events = stream_events(TestClient(create_app(settings(), llm=fake)))
    types = [t for t, _ in events]
    assert "error" in types and types[-1] == "done"
    error = next(e for t, e in events if t == "error")
    assert error["code"] == "stream_interrupted"
    shown = "".join(e["text"] for t, e in events if t == "token")
    assert "BACKUPTEXT" not in shown
    assert [c["model"] for c in fake.calls] == ["fake-standard"]


def test_stream_total_outage_is_a_clear_error_event() -> None:
    fake = FakeLLMProvider()
    fake.always_fail("fake-standard", "server_error")
    fake.always_fail("fake-backup", "server_error")
    events = stream_events(TestClient(create_app(settings(), llm=fake)))
    assert [t for t, _ in events] == ["error", "done"]
    assert events[0][1]["code"] == "llm_unavailable"
    assert "temporarily unavailable" in events[0][1]["message"]


# --- agent ------------------------------------------------------------------------------------
async def test_agent_total_outage_ends_the_run_with_a_clear_message(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    fake = FakeLLMProvider()
    fake.always_fail("fake-standard", "server_error")
    fake.always_fail("fake-backup", "timeout")
    app = make_app(url, fake, model_fallbacks_standard="fake-backup", **FAST_RETRY)
    async with client(app) as c:
        out = await run(c, ALICE)
    assert out["state"] == "error" and out["error_code"] == "llm_unavailable"
    assert "temporarily unavailable" in out["message"]


# --- degraded retrieval -----------------------------------------------------------------------
class BrokenRepo(SqliteKnowledgeRepository):
    async def search_vector(self, *a: Any, **k: Any) -> Any:
        raise RuntimeError("vector store is down: password=hunter2")

    async def search_text(self, *a: Any, **k: Any) -> Any:
        raise RuntimeError("vector store is down")


def broken_app(llm: FakeLLMProvider, **kw: Any) -> TestClient:
    repo = BrokenRepo(make_engine("sqlite://"))
    asyncio.run(_seed(repo))
    return TestClient(create_app(settings(**kw), llm=llm, knowledge=repo))


def test_chat_degrades_without_documents_and_says_so() -> None:
    llm = FakeLLMProvider([FakeStep(text="General answer.")])
    resp = broken_app(llm).post("/v1/chat", json={"message": "annual leave days"}, headers=H)
    body = resp.json()
    assert resp.status_code == 200 and body["citations"] == []
    assert "document search is temporarily unavailable" in body["message"].lower()
    assert body["message"].endswith("General answer.") and len(body["warnings"]) == 1
    assert "hunter2" not in resp.text
    sent = llm.calls[0]["messages"]
    assert not any("untrusted_context" in m.content for m in sent if m.role == "user")


def test_degraded_answers_are_never_cached() -> None:
    llm = FakeLLMProvider([FakeStep(text="one"), FakeStep(text="two")])
    c = broken_app(llm, cache_enabled=True)
    first = c.post("/v1/chat", json={"message": "annual leave days"}, headers=H).json()
    second = c.post("/v1/chat", json={"message": "annual leave days"}, headers=H).json()
    assert second["cache"] is None and len(llm.calls) == 2 and first["warnings"]


def test_chat_refuses_when_configured_to_refuse() -> None:
    llm = FakeLLMProvider()
    resp = broken_app(llm, retrieval_failure_mode="refuse").post(
        "/v1/chat", json={"message": "annual leave days"}, headers=H
    )
    assert resp.status_code == 503 and "can't answer policy questions" in resp.json()["detail"]
    assert llm.calls == []  # no model call without documents


def test_stream_discloses_degraded_retrieval_before_the_first_token() -> None:
    llm = FakeLLMProvider([FakeStep(text="General answer.")])
    events = stream_events(broken_app(llm), "annual leave days")
    types = [t for t, _ in events]
    assert types[0] == "warning" and types.index("warning") < types.index("token")
    assert events[0][1]["code"] == "retrieval_unavailable"


async def test_agent_degrades_with_a_warning(tmp_path: Path) -> None:
    url = db_url(tmp_path)
    await seed(url)
    repo = BrokenRepo(make_engine("sqlite://"))
    await _seed(repo)
    llm = FakeLLMProvider([FakeStep(text="done")])
    s = settings(
        db_url=url,
        memory_enabled=False,
        policy_path=ROOT / "config" / "policy.yaml",
        tools_manifest_path=ROOT / "config" / "tools" / "tickets.yaml",
        rate_limit_burst=1000,
        rate_limit_per_min=100000,
        tenant_rate_limit_burst=1000,
        tenant_rate_limit_per_min=100000,
    )
    app = create_app(s, llm=llm, knowledge=repo)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        out = await run(c, ALICE)
    assert out["state"] == "completed" and "document search" in out["warnings"][0].lower()


pytestmark = pytest.mark.filterwarnings("ignore")
