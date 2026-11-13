"""Tests for demo safety: demo_paused, output token cap, short retention, and /v1/public/config."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider, FakeStep

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


def _settings(**overrides: object) -> Settings:
    return Settings(env="test", prompts_dir=ROOT / "prompts", **overrides)  # type: ignore[arg-type]


def test_public_config_exposes_synthetic_disclosure_and_no_secrets() -> None:
    app = create_app(
        _settings(
            demo_mode=True,
            demo_paused=False,
            max_output_tokens=512,
            daily_token_quota=25_000,
            tenant_daily_token_budget=200_000,
            conversation_retention_days=7,
            metrics_token="super-secret-token",
        ),
        llm=FakeLLMProvider(),
    )
    client = TestClient(app)
    resp = client.get("/v1/public/config")  # no auth headers required
    assert resp.status_code == 200
    body = resp.json()
    assert body["demo_mode"] is True
    assert body["synthetic_data"] is True
    assert body["demo_paused"] is False
    assert body["max_output_tokens"] == 512
    assert body["daily_token_quota"] == 25_000
    assert body["tenant_daily_token_budget"] == 200_000
    assert body["conversation_retention_days"] == 7
    assert "synthetic" in body["notice"].lower()
    assert "super-secret-token" not in resp.text


def test_demo_paused_blocks_interactive_routes_and_keeps_health_and_public_open() -> None:
    app = create_app(
        _settings(demo_mode=True, demo_paused=True),
        llm=FakeLLMProvider(),
    )
    client = TestClient(app)

    for method, path, payload in (
        ("POST", "/v1/chat", {"message": "hello"}),
        ("POST", "/v1/chat/stream", {"message": "hello"}),
        ("POST", "/v1/agent/runs", {"message": "list tickets"}),
        ("GET", "/v1/approvals", None),
        ("GET", "/v1/memory", None),
    ):
        resp = client.request(method, path, json=payload, headers=HEADERS)
        assert resp.status_code == 503, f"{method} {path} expected 503 got {resp.status_code}"
        assert resp.json()["code"] == "demo_paused"
        assert resp.headers.get("retry-after") == "300"

    assert client.get("/healthz").status_code == 200
    assert client.get("/docs").status_code == 200
    cfg = client.get("/v1/public/config")
    assert cfg.status_code == 200
    assert cfg.json()["demo_paused"] is True


def test_max_output_tokens_forwarded_to_chat_stream_and_agent() -> None:
    fake = FakeLLMProvider(
        [
            FakeStep(text="chat answer"),
            FakeStep(text="stream answer"),
            FakeStep(text="agent answer"),
        ]
    )
    app = create_app(
        _settings(max_output_tokens=256),
        llm=fake,
    )
    client = TestClient(app)

    r1 = client.post("/v1/chat", json={"message": "hi"}, headers=HEADERS)
    assert r1.status_code == 200
    r2 = client.post("/v1/chat/stream", json={"message": "hi"}, headers=HEADERS)
    assert r2.status_code == 200
    r3 = client.post("/v1/agent/runs", json={"message": "hi"}, headers=HEADERS)
    assert r3.status_code == 200

    assert len(fake.calls) == 3
    assert [c["max_tokens"] for c in fake.calls] == [256, 256, 256]
