"""Postgres fixtures for the contract suites. Skipped unless AIPLATFORM_TEST_PG_DSN is set."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def _isolated_default_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apps built from default settings must never touch a file DB during tests."""
    monkeypatch.setenv("AIPLATFORM_DB_URL", "sqlite://")


@pytest.fixture
def pg_repo() -> Iterator[Any]:
    dsn = os.environ.get("AIPLATFORM_TEST_PG_DSN")
    if not dsn:
        pytest.skip("AIPLATFORM_TEST_PG_DSN not set (no Postgres available)")
    from aiplatform.retrieval.postgres_repo import PostgresKnowledgeRepository

    repo = PostgresKnowledgeRepository.for_testing(dsn)
    try:
        yield repo
    finally:
        repo.drop_all()


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)],
)
def store_engine(request: pytest.FixtureRequest) -> Iterator[Any]:
    """A fresh engine with the full schema on each adapter (Postgres: RLS roles, own schema)."""
    if request.param == "sqlite":
        from aiplatform.db.engine import make_engine
        from aiplatform.db.schema import metadata

        engine = make_engine("sqlite://")
        metadata.create_all(engine)
        yield engine
        engine.dispose()
        return
    dsn = os.environ.get("AIPLATFORM_TEST_PG_DSN")
    if not dsn:
        pytest.skip("AIPLATFORM_TEST_PG_DSN not set (no Postgres available)")
    from aiplatform.retrieval.postgres_repo import PostgresKnowledgeRepository

    repo = PostgresKnowledgeRepository.for_testing(dsn)
    try:
        yield repo.engine
    finally:
        repo.drop_all()
