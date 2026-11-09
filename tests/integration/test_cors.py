"""CORS allow-list and startup validation tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


def _settings(**overrides: object) -> Settings:
    return Settings(env="test", prompts_dir=ROOT / "prompts", **overrides)  # type: ignore[arg-type]


def _prod_base(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "env": "prod",
        "llm_provider": "litellm",
        "model_fast": "m-fast",
        "model_standard": "m-std",
        "model_strong": "m-strong",
        "embedding_model": "m-emb",
        "auth_mode": "oidc",
        "oidc_issuer": "https://proj.supabase.co/auth/v1",
        "oidc_audience": "authenticated",
        "oidc_jwks_url": "https://proj.supabase.co/auth/v1/.well-known/jwks.json",
    }
    base.update(overrides)
    return base


def test_cors_allowed_origin_gets_header_without_credentials() -> None:
    app = create_app(
        _settings(cors_origins="https://demo.vercel.app, http://localhost:5173"),
        llm=FakeLLMProvider(),
    )
    client = TestClient(app)
    resp = client.get("/healthz", headers={"Origin": "https://demo.vercel.app"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "https://demo.vercel.app"
    assert resp.headers.get("access-control-allow-credentials") is None


def test_cors_denied_origin_receives_no_allow_origin_header() -> None:
    app = create_app(
        _settings(cors_origins="https://demo.vercel.app"),
        llm=FakeLLMProvider(),
    )
    client = TestClient(app)
    resp = client.get("/healthz", headers={"Origin": "https://evil.example"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers


def test_cors_preflight_allowed_and_denied() -> None:
    app = create_app(
        _settings(cors_origins="https://demo.vercel.app"),
        llm=FakeLLMProvider(),
    )
    client = TestClient(app)
    ok = client.options(
        "/v1/chat",
        headers={
            "Origin": "https://demo.vercel.app",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "https://demo.vercel.app"
    assert "POST" in ok.headers.get("access-control-allow-methods", "")
    assert ok.headers.get("access-control-allow-credentials") is None

    denied = client.options(
        "/v1/chat",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers


def test_cors_validation_rejects_wildcard_and_http_in_prod() -> None:
    with pytest.raises(ValidationError, match="wildcard"):
        Settings(**_prod_base(cors_origins="*"))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="https"):
        Settings(**_prod_base(cors_origins="http://demo.vercel.app"))  # type: ignore[arg-type]
    # Explicit https origin succeeds in prod
    cfg = Settings(**_prod_base(cors_origins="https://demo.vercel.app"))  # type: ignore[arg-type]
    assert cfg.parsed_cors_origins() == ["https://demo.vercel.app"]


@pytest.mark.parametrize(
    "bad",
    [
        "https://demo.vercel.app/",
        "https://demo.vercel.app/path",
        "ftp://demo.vercel.app",
        "demo.vercel.app",
    ],
)
def test_cors_validation_rejects_malformed_origins(bad: str) -> None:
    with pytest.raises(ValidationError):
        _settings(cors_origins=bad)
