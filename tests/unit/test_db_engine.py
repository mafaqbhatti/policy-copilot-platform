"""Tests for database engine options, pooler modes, and prod SSL validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from aiplatform.config import Settings
from aiplatform.db.engine import EngineOptions, build_postgres_engine_kwargs, make_engine


def _prod_pg(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "env": "prod",
        "db_url": "postgresql+psycopg://postgres:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        "db_sslmode": "require",
        "db_pooler_mode": "transaction",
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


def test_postgres_engine_kwargs_direct_and_session_keep_prepared_statements() -> None:
    for mode in ("direct", "session"):
        kw = build_postgres_engine_kwargs(
            EngineOptions(
                pool_size=4,
                max_overflow=2,
                pool_recycle_s=900,
                connect_timeout_s=8,
                sslmode="require",
                pooler_mode=mode,  # type: ignore[arg-type]
            )
        )
        assert kw["pool_pre_ping"] is True
        assert kw["pool_size"] == 4
        assert kw["max_overflow"] == 2
        assert kw["pool_recycle"] == 900
        assert kw["connect_args"] == {"connect_timeout": 8, "sslmode": "require"}
        assert "prepare_threshold" not in kw["connect_args"]


def test_postgres_engine_kwargs_transaction_mode_disables_prepared_statements() -> None:
    kw = build_postgres_engine_kwargs(
        EngineOptions(
            pool_size=3,
            max_overflow=1,
            pool_recycle_s=600,
            connect_timeout_s=5,
            sslmode="require",
            pooler_mode="transaction",
        )
    )
    assert kw["connect_args"]["prepare_threshold"] is None
    assert kw["connect_args"]["sslmode"] == "require"
    assert kw["connect_args"]["connect_timeout"] == 5


def test_prod_postgres_requires_ssl() -> None:
    for weak in ("disable", "allow", "prefer"):
        with pytest.raises(ValidationError, match="db_sslmode"):
            Settings(**_prod_pg(db_sslmode=weak))  # type: ignore[arg-type]
    ok = Settings(**_prod_pg(db_sslmode="require"))  # type: ignore[arg-type]
    assert ok.db_pooler_mode == "transaction"
    assert ok.db_sslmode == "require"


def test_make_engine_builds_postgres_engine_without_connecting() -> None:
    engine = make_engine(
        "postgresql+psycopg://user:pass@localhost:6543/postgres",
        options=EngineOptions(
            pool_size=3, max_overflow=2, pooler_mode="transaction", sslmode="require"
        ),
    )
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.pool.size() == 3  # type: ignore[attr-defined]
    finally:
        engine.dispose()
