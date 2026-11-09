"""Tests for proxy headers, security headers, request body limits, /docs, and /metrics."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


def _settings(**overrides: object) -> Settings:
    return Settings(env="test", prompts_dir=ROOT / "prompts", **overrides)  # type: ignore[arg-type]


def test_security_headers_present_and_hsts_only_in_prod() -> None:
    app = create_app(_settings(), llm=FakeLLMProvider())
    client = TestClient(app)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "camera=()" in resp.headers["permissions-policy"]
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert "strict-transport-security" not in resp.headers


def test_security_headers_include_hsts_in_prod_and_metrics_stay_protected() -> None:
    prod_settings = Settings(
        env="prod",
        prompts_dir=ROOT / "prompts",
        llm_provider="litellm",
        model_fast="m-fast",
        model_standard="m-std",
        model_strong="m-strong",
        embedding_model="m-emb",
        auth_mode="oidc",
        oidc_issuer="https://proj.supabase.co/auth/v1",
        oidc_audience="authenticated",
        oidc_jwks_url="https://proj.supabase.co/auth/v1/.well-known/jwks.json",
        metrics_token="secret-metrics-token",
    )
    app = create_app(prod_settings, llm=FakeLLMProvider())
    client = TestClient(app)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert "max-age=31536000" in resp.headers["strict-transport-security"]

    # /docs stays readable with Swagger CSP
    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "swagger-ui" in docs.text.lower()
    assert "cdn.jsdelivr.net" in docs.headers["content-security-policy"]

    # /metrics stays token-protected
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer secret-metrics-token"})
    assert ok.status_code == 200


def test_request_size_limit_blocks_oversized_content_length_and_streamed_body() -> None:
    app = create_app(_settings(max_request_body_bytes=1024), llm=FakeLLMProvider())
    client = TestClient(app)

    # Normal payload succeeds
    ok = client.post("/v1/chat", json={"message": "hello"}, headers=HEADERS)
    assert ok.status_code == 200

    # Oversized Content-Length rejected with 413 + security headers
    big = client.post(
        "/v1/chat", content=b"x" * 2048, headers={**HEADERS, "content-type": "application/json"}
    )
    assert big.status_code == 413
    assert big.headers["x-content-type-options"] == "nosniff"

    # Oversized chunked/streamed body (no Content-Length) rejected with 413
    def chunks() -> Iterator[bytes]:
        yield b'{"message":"'
        yield b"a" * 1500
        yield b'"}'

    streamed = client.post(
        "/v1/chat",
        content=chunks(),
        headers={**HEADERS, "content-type": "application/json"},
    )
    assert streamed.status_code == 413


def test_proxy_headers_trusted_only_from_configured_proxy() -> None:
    app = create_app(_settings(trusted_proxy_hosts="10.0.0.1"), llm=FakeLLMProvider())

    @app.get("/_test_proto")
    async def _proto(request: Request) -> dict[str, str]:
        return {
            "scheme": request.url.scheme,
            "client": request.client.host if request.client else "",
        }

    # TestClient default client host is "testclient" (untrusted) -> forwarded headers ignored
    untrusted = TestClient(app)
    r1 = untrusted.get(
        "/_test_proto",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.5"},
    )
    assert r1.status_code == 200
    assert r1.json()["scheme"] == "http"
    assert r1.json()["client"] != "203.0.113.5"

    # Trusted client IP honors X-Forwarded-Proto and X-Forwarded-For
    trusted = TestClient(app, client=("10.0.0.1", 50000))
    r2 = trusted.get(
        "/_test_proto",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.5"},
    )
    assert r2.status_code == 200
    assert r2.json()["scheme"] == "https"
    assert r2.json()["client"] == "203.0.113.5"
