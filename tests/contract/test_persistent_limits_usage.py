"""Tests for persistent SqlQuotaStore and SqlUsageRecorder across app restarts."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aiplatform.api.app import create_app
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider, FakeStep
from aiplatform.limits.quota import SqlQuotaStore
from aiplatform.observability.usage import InMemoryUsageRecorder, SqlUsageRecorder, UsageEntry

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"x-tenant-id": "acme", "x-user-id": "alice", "x-roles": "employee"}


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


def test_sql_quota_and_usage_survive_app_restart(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'persist.sqlite3').as_posix()}"
    cfg = Settings(
        env="test",
        prompts_dir=ROOT / "prompts",
        db_url=db_url,
        quota_store="sql",
        usage_store="sql",
        daily_token_quota=50,
        tenant_daily_token_budget=100,
    )
    app1 = create_app(
        cfg,
        llm=FakeLLMProvider([FakeStep(text="ok", prompt_tokens=30, completion_tokens=25)]),
    )
    assert isinstance(app1.state.limits.quota, SqlQuotaStore)
    assert isinstance(app1.state.usage, SqlUsageRecorder)

    c1 = TestClient(app1)
    r1 = c1.post("/v1/chat", json={"message": "hello"}, headers=HEADERS)
    assert r1.status_code == 200
    totals1 = app1.state.usage.totals("acme", "alice")
    assert totals1.prompt_tokens == 30
    assert totals1.completion_tokens == 25
    assert totals1.requests == 1
    app1.state.db_engine.dispose()

    # Simulate process restart: brand-new app against the same database file
    app2 = create_app(cfg, llm=FakeLLMProvider([FakeStep(text="should not run")]))
    c2 = TestClient(app2)
    r2 = c2.post("/v1/chat", json={"message": "second call"}, headers=HEADERS)
    assert r2.status_code == 429
    assert "quota" in r2.json()["detail"].lower()

    # Usage totals persisted across restart
    totals2 = app2.state.usage.totals("acme", "alice")
    assert totals2.prompt_tokens == 30
    assert totals2.completion_tokens == 25
    assert totals2.requests == 1
    app2.state.db_engine.dispose()


def test_sql_usage_recorder_isolates_tenants_and_dedupes_run_id(tmp_path: Path) -> None:
    db_url = f"sqlite:///{(tmp_path / 'usage.sqlite3').as_posix()}"
    cfg = Settings(env="test", db_url=db_url, usage_store="sql")
    app = create_app(cfg, llm=FakeLLMProvider())
    rec = app.state.usage
    assert isinstance(rec, SqlUsageRecorder)

    entry = UsageEntry(
        tenant_id="acme",
        user_id="alice",
        run_id="r-1",
        model="m1",
        provider="fake",
        prompt_tokens=10,
        completion_tokens=20,
        cost_estimate_usd=0.003,
    )
    rec.record(entry)
    rec.record(entry)  # duplicate run_id ignored
    rec.record(
        entry.model_copy(update={"tenant_id": "other", "run_id": "r-2", "prompt_tokens": 99})
    )

    t_acme = rec.totals("acme")
    assert t_acme.prompt_tokens == 10
    assert t_acme.completion_tokens == 20
    assert t_acme.requests == 1
    assert t_acme.cost_estimate_usd == pytest.approx(0.003)

    t_other = rec.totals("other")
    assert t_other.prompt_tokens == 99
    assert t_other.requests == 1
    app.state.db_engine.dispose()


def test_prod_rejects_in_memory_stores_and_dev_defaults_to_memory() -> None:
    dev = Settings(env="dev")
    assert dev.use_sql_quota() is False
    assert dev.use_sql_usage() is False
    app_dev = create_app(Settings(env="test", prompts_dir=ROOT / "prompts"), llm=FakeLLMProvider())
    assert isinstance(app_dev.state.usage, InMemoryUsageRecorder)

    prod = Settings(**_prod_base())  # type: ignore[arg-type]
    assert prod.use_sql_quota() is True
    assert prod.use_sql_usage() is True

    with pytest.raises(ValidationError, match="quota_store"):
        Settings(**_prod_base(quota_store="memory"))  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="usage_store"):
        Settings(**_prod_base(usage_store="memory"))  # type: ignore[arg-type]
