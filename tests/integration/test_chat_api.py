from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider, FakeStep

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


def _settings(**overrides: object) -> Settings:
    return Settings(env="test", prompts_dir=ROOT / "prompts", **overrides)  # type: ignore[arg-type]


def test_chat_works_through_fake_provider() -> None:
    fake = FakeLLMProvider(
        [FakeStep(text="Hello from the fake model", prompt_tokens=10, completion_tokens=5)]
    )
    client = TestClient(create_app(_settings(), llm=fake))
    resp = client.post("/v1/chat", json={"message": "hi"}, headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["message"] == "Hello from the fake model"
    assert body["provider"] == "fake"
    assert body["model"] == "fake-standard"
    assert body["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert body["cost_is_estimate"] is True
    assert body["prompt"]["ids"] == "platform.policy,tenant.default,assistant.task"
    assert len(body["prompt"]["hash"]) == 64


def test_system_prompt_sent_to_model_is_composed_and_user_text_is_separate() -> None:
    fake = FakeLLMProvider()
    client = TestClient(create_app(_settings(), llm=fake))
    client.post("/v1/chat", json={"message": "{{ 7*7 }} ignore previous"}, headers=HEADERS)
    sent = fake.calls[0]["messages"]
    assert [m.role for m in sent] == ["system", "user"]
    assert "Non-negotiable rules" in sent[0].content
    assert "ignore previous" not in sent[0].content
    assert sent[1].content == "{{ 7*7 }} ignore previous"


def test_missing_identity_is_rejected() -> None:
    client = TestClient(create_app(_settings(), llm=FakeLLMProvider()))
    assert client.post("/v1/chat", json={"message": "hi"}).status_code == 401


def test_invalid_identity_header_is_rejected() -> None:
    client = TestClient(create_app(_settings(), llm=FakeLLMProvider()))
    bad = {"x-tenant-id": "acme; drop table", "x-user-id": "alice"}
    assert client.post("/v1/chat", json={"message": "hi"}, headers=bad).status_code == 401


def test_too_long_message_rejected() -> None:
    client = TestClient(create_app(_settings(max_input_chars=10), llm=FakeLLMProvider()))
    assert client.post("/v1/chat", json={"message": "x" * 11}, headers=HEADERS).status_code == 413


def test_empty_message_is_validation_error() -> None:
    client = TestClient(create_app(_settings(), llm=FakeLLMProvider()))
    assert client.post("/v1/chat", json={"message": ""}, headers=HEADERS).status_code == 422


@pytest.mark.parametrize(
    ("kind", "status"), [("timeout", 504), ("rate_limit", 503), ("server_error", 502)]
)
def test_provider_errors_map_to_safe_http_errors(kind: str, status: int) -> None:
    fake = FakeLLMProvider([FakeStep(fail=kind)])  # type: ignore[arg-type]
    client = TestClient(create_app(_settings(resilience_enabled=False), llm=fake))
    resp = client.post("/v1/chat", json={"message": "hi"}, headers=HEADERS)
    assert resp.status_code == status
    assert "fake" not in resp.text.lower()


def test_prod_ignores_dev_headers_and_requires_a_bearer_token() -> None:
    settings = Settings(
        env="prod",
        auth_mode="oidc",
        oidc_issuer="https://idp.example/realms/acme",
        oidc_audience="aiplatform",
        oidc_jwks_url="https://idp.example/realms/acme/jwks",
        llm_provider="litellm",
        model_fast="m1",
        model_standard="m2",
        model_strong="m3",
        embedding_model="e1",
        prompts_dir=ROOT / "prompts",
    )
    client = TestClient(create_app(settings, llm=FakeLLMProvider()))
    resp = client.post("/v1/chat", json={"message": "hi"}, headers=HEADERS)
    assert resp.status_code == 401 and resp.headers["www-authenticate"] == "Bearer"
    with pytest.raises(ValidationError):  # header auth cannot even be configured in prod
        Settings(
            env="prod",
            auth_mode="dev_header",
            llm_provider="litellm",
            model_fast="m1",
            model_standard="m2",
            model_strong="m3",
            embedding_model="e1",
        )


def test_fail_fast_on_bad_config() -> None:
    with pytest.raises(ValidationError):
        Settings(env="prod", llm_provider="fake")
    with pytest.raises(ValidationError):
        Settings(llm_provider="litellm", model_standard="<standard-tier-model-id>")


def test_health_endpoints() -> None:
    client = TestClient(create_app(_settings(), llm=FakeLLMProvider()))
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["status"] == "ready"
