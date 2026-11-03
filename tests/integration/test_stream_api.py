from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi.testclient import TestClient

from aiplatform.agent.run_store import InMemoryRunStore
from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider, FakeStep

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


def _settings(**kw: Any) -> Settings:
    return Settings(env="test", prompts_dir=ROOT / "prompts", **kw)


def _parse(text: str) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for frame in text.split("\n\n"):
        if not frame.strip() or frame.startswith(":"):
            continue
        etype = ""
        data = ""
        for line in frame.split("\n"):
            if line.startswith("event: "):
                etype = line[7:]
            elif line.startswith("data: "):
                data += line[6:]
        out.append((etype, json.loads(data)))
    return out


def test_stream_endpoint_emits_typed_events_in_order() -> None:
    fake = FakeLLMProvider(
        [FakeStep(text="alpha beta gamma delta epsilon zeta eta theta iota kappa")]
    )
    client = TestClient(create_app(_settings(), llm=fake))
    with client.stream("POST", "/v1/chat/stream", json={"message": "hi"}, headers=HEADERS) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    events = _parse(body)
    assert [t for t, _ in events[:-1]] == ["token"] * (len(events) - 1)
    last_type, last = events[-1]
    assert last_type == "done" and last["status"] == "completed"
    assert last["usage"]["total_tokens"] > 0 and last["run_id"]
    text = "".join(d["text"] for t, d in events if t == "token")
    assert text == "alpha beta gamma delta epsilon zeta eta theta iota kappa"


def test_stream_requires_identity_and_respects_length_limit() -> None:
    client = TestClient(create_app(_settings(max_input_chars=5), llm=FakeLLMProvider()))
    assert client.post("/v1/chat/stream", json={"message": "hi"}).status_code == 401
    assert (
        client.post("/v1/chat/stream", json={"message": "x" * 6}, headers=HEADERS).status_code
        == 413
    )


def test_stream_upstream_failure_is_an_error_event_not_an_http_error() -> None:
    fake = FakeLLMProvider([FakeStep(fail="server_error")])
    client = TestClient(create_app(_settings(resilience_enabled=False), llm=fake))
    with client.stream("POST", "/v1/chat/stream", json={"message": "hi"}, headers=HEADERS) as r:
        body = "".join(r.iter_text())
    events = _parse(body)
    assert [t for t, _ in events] == ["error", "done"]
    assert events[0][1]["code"] == "upstream_unavailable"


def test_chat_page_is_served() -> None:
    client = TestClient(create_app(_settings(), llm=FakeLLMProvider()))
    page = client.get("/")
    assert page.status_code == 200 and "/v1/chat/stream" in page.text


@asynccontextmanager
async def _serve(app: Any) -> AsyncIterator[str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


async def test_real_http_disconnect_cancels_upstream_and_persists_run() -> None:
    fake = FakeLLMProvider([FakeStep(chunks=[f"w{i} " for i in range(500)], delay_s=0.02)])
    runs = InMemoryRunStore()
    app = create_app(_settings(), llm=fake, run_store=runs)
    async with _serve(app) as base, httpx.AsyncClient(base_url=base, timeout=10) as client:
        async with client.stream(
            "POST", "/v1/chat/stream", json={"message": "hi"}, headers=HEADERS
        ) as resp:
            async for chunk in resp.aiter_text():
                if "event: token" in chunk:
                    break
        # leaving the context closes the connection mid-stream
        record = None
        for _ in range(100):
            await asyncio.sleep(0.05)
            records = list(runs._runs.values())
            if records and records[0].state != "running":
                record = records[0]
                break
    assert record is not None, "run was never finalized after disconnect"
    assert record.state == "cancelled" and record.complete is False
    assert fake.cancelled_streams == 1
