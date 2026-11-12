"""Tests for `cli init-db`, `supabase/migrations/0001_init.sql` parity, and embedding_dim guards."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from aiplatform.cli import init_db
from aiplatform.config import Settings
from aiplatform.db.postgres_ddl import (
    DEFAULT_MIGRATION_EMBEDDING_DIM,
    parse_vector_dim,
    render_postgres_ddl,
    verify_embedding_dim,
    verify_embedding_vector_dim,
)
from aiplatform.db.schema import TENANT_TABLES

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_0001 = ROOT / "supabase" / "migrations" / "0001_init.sql"


def test_migration_0001_matches_rendered_ddl_exactly() -> None:
    assert MIGRATION_0001.exists(), "supabase/migrations/0001_init.sql must be generated"
    expected = render_postgres_ddl(
        embedding_dim=DEFAULT_MIGRATION_EMBEDDING_DIM,
        use_pgvector=True,
    )
    actual = MIGRATION_0001.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert actual == expected


def test_migration_0001_contains_rls_grants_and_data_api_lockdown() -> None:
    sql = MIGRATION_0001.read_text(encoding="utf-8")
    assert "CREATE EXTENSION IF NOT EXISTS vector;" in sql
    assert "CREATE ROLE aiplatform_app NOLOGIN;" in sql
    assert "GRANT aiplatform_app TO" in sql
    assert f"vector({DEFAULT_MIGRATION_EMBEDDING_DIM})" in sql
    assert "REVOKE UPDATE, DELETE ON audit_log FROM aiplatform_app;" in sql
    for table in TENANT_TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in sql
        assert f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM anon;" in sql
        assert f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM authenticated;" in sql


def test_cli_init_db_is_idempotent_on_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "init.sqlite3"
    cfg = Settings(env="test", db_url=f"sqlite:///{db_file.as_posix()}")
    msg1 = init_db(cfg)
    msg2 = init_db(cfg)
    assert "sqlite" in msg1
    assert "sqlite" in msg2

    eng = sa.create_engine(cfg.db_url)
    try:
        tables = set(sa.inspect(eng).get_table_names())
    finally:
        eng.dispose()
    for table in TENANT_TABLES:
        assert table in tables


def test_parse_and_verify_embedding_dim() -> None:
    assert parse_vector_dim("vector(1536)") == 1536
    assert parse_vector_dim("vector(64)") == 64
    assert parse_vector_dim("text") is None
    assert parse_vector_dim(None) is None

    verify_embedding_vector_dim([0.1, 0.2, 0.3], 3)
    with pytest.raises(ValueError, match="AIPLATFORM_EMBEDDING_DIM=1536"):
        verify_embedding_vector_dim([0.1] * 64, 1536)


def test_verify_embedding_dim_fails_loudly_on_column_mismatch() -> None:
    class _FakeResult:
        def __init__(self, value: str | None) -> None:
            self._value = value

        def first(self) -> tuple[str | None] | None:
            return (self._value,) if self._value is not None else None

    class _FakeConn:
        def __init__(self, col_type: str | None) -> None:
            self._col_type = col_type

        def __enter__(self) -> _FakeConn:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, _stmt: object) -> _FakeResult:
            return _FakeResult(self._col_type)

    class _FakeEngine:
        def __init__(self, col_type: str | None) -> None:
            self._col_type = col_type

        def connect(self) -> _FakeConn:
            return _FakeConn(self._col_type)

    # Matching dimension passes
    verify_embedding_dim(_FakeEngine("vector(1536)"), 1536)  # type: ignore[arg-type]
    # Missing column (non-pgvector) passes
    verify_embedding_dim(_FakeEngine(None), 1536)  # type: ignore[arg-type]
    # Mismatched dimension raises loudly
    with pytest.raises(ValueError, match="has dimension 64, but AIPLATFORM_EMBEDDING_DIM=1536"):
        verify_embedding_dim(_FakeEngine("vector(64)"), 1536)  # type: ignore[arg-type]
