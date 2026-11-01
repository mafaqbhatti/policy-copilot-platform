"""Postgres-only DDL layered on the portable schema: tsvector index, RLS, optional pgvector.

Verification status (see docs/VERIFICATION.md):
- tsvector column + GIN index, RLS policies and the app role: VERIFIED against a local
  PostgreSQL 16 in the sandbox.
- pgvector column, HNSW index and `<=>` search: UNVERIFIED (the extension cannot be installed here).
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from aiplatform.db.schema import TENANT_TABLES, metadata

APP_ROLE = "aiplatform_app"


def ensure_app_role(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') "
                f"THEN CREATE ROLE {APP_ROLE} NOLOGIN; END IF; END $$"
            )
        )


def detect_pgvector(engine: Engine) -> bool:
    """True if the `vector` extension can be created in this database."""
    with engine.connect() as conn:
        available = conn.execute(
            sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
        ).first()
    if available is None:
        return False
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
    except sa.exc.DBAPIError:
        return False
    return True


def create_postgres_schema(
    engine: Engine, *, embedding_dim: int, use_pgvector: bool, schema: str | None = None
) -> None:
    """Create tables, tsvector index, RLS policies and (optionally) the pgvector column."""
    ensure_app_role(engine)
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS tsv tsvector GENERATED ALWAYS AS "
                "(to_tsvector('english', coalesce(heading, '') || ' ' || text)) STORED"
            )
        )
        conn.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_chunks_tsv ON chunks USING gin (tsv)"))
        if use_pgvector:
            # VERIFY: requires pgvector; dimension is fixed per column.
            conn.execute(
                sa.text(
                    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS "
                    f"embedding_vec vector({int(embedding_dim)})"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw ON chunks "
                    "USING hnsw (embedding_vec vector_cosine_ops)"
                )
            )
        for table in TENANT_TABLES:
            conn.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
            conn.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
            conn.execute(sa.text(f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
            conn.execute(
                sa.text(
                    f"CREATE POLICY tenant_isolation ON {table} "
                    "USING (tenant_id = current_setting('app.tenant_id', true)) "
                    "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
                )
            )
            conn.execute(sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}"))
        # The audit log is append-only for the application role (the table owner can still alter
        # it; protect that role separately in production).
        conn.execute(sa.text(f"REVOKE UPDATE, DELETE ON audit_log FROM {APP_ROLE}"))
        if schema:
            conn.execute(sa.text(f"GRANT USAGE ON SCHEMA {schema} TO {APP_ROLE}"))
