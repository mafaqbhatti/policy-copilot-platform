"""Postgres fixtures for the contract suites. Skipped unless AIPLATFORM_TEST_PG_DSN is set."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest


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
