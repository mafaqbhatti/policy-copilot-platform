"""Postgres-only DDL layered on the portable schema: tsvector index, RLS, pgvector, Data API lock.

Single source of truth: both `create_postgres_schema()` (used by `python -m aiplatform.cli init-db`)
and `supabase/migrations/0001_init.sql` are rendered from `postgres_ddl_statements()`.

Verification status (see docs/VERIFICATION.md):
- tsvector column + GIN index, RLS policies and the app role: VERIFIED against a local
  PostgreSQL 16 in the sandbox.
- pgvector column, HNSW index, `<=>` search, and Supabase Data API revokes: UNVERIFIED
  against a live Postgres+pgvector / Supabase instance.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateIndex, CreateTable

from aiplatform.db.schema import TENANT_TABLES, metadata

APP_ROLE = "aiplatform_app"
DEFAULT_MIGRATION_EMBEDDING_DIM = 768
_VECTOR_DIM_RE = re.compile(r"^vector\((\d+)\)$")


def parse_vector_dim(type_name: str | None) -> int | None:
    """Parse PostgreSQL `format_type()` output like `'vector(1536)'` into `1536`."""
    if not type_name:
        return None
    match = _VECTOR_DIM_RE.match(type_name.strip().lower())
    return int(match.group(1)) if match else None


def verify_embedding_vector_dim(vector: Sequence[float], expected_dim: int) -> None:
    """Fail loudly when an embedding vector length differs from AIPLATFORM_EMBEDDING_DIM."""
    actual = len(vector)
    if actual != expected_dim:
        raise ValueError(
            f"embedding model returned dimension {actual}, "
            f"but AIPLATFORM_EMBEDDING_DIM={expected_dim}"
        )


def verify_embedding_dim(engine: Engine, expected_dim: int) -> None:
    """Fail loudly if `chunks.embedding_vec` exists with a dimension != `expected_dim`."""
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT format_type(a.atttypid, a.atttypmod) "
                "FROM pg_attribute a "
                "WHERE a.attrelid = to_regclass('chunks') "
                "  AND a.attname = 'embedding_vec' "
                "  AND NOT a.attisdropped"
            )
        ).first()
    if row is None or row[0] is None:
        return
    actual = parse_vector_dim(str(row[0]))
    if actual is not None and actual != expected_dim:
        raise ValueError(
            f"chunks.embedding_vec has dimension {actual}, "
            f"but AIPLATFORM_EMBEDDING_DIM={expected_dim}. "
            "Update AIPLATFORM_EMBEDDING_DIM or migrate the vector column before starting."
        )


def ensure_app_role(engine: Engine) -> None:
    """Create `aiplatform_app` and grant it to the current login role so `SET LOCAL ROLE` works."""
    with engine.begin() as conn:
        conn.execute(sa.text(_app_role_block()))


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


def _app_role_block() -> str:
    template = (
        "DO $$\n"
        "BEGIN\n"
        "    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '__ROLE__') THEN\n"
        "        CREATE ROLE __ROLE__ NOLOGIN;\n"
        "    END IF;\n"
        "    EXECUTE format('GRANT __ROLE__ TO %I', current_user);\n"
        "    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN\n"
        "        EXECUTE 'GRANT __ROLE__ TO postgres';\n"
        "    END IF;\n"
        "    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'extensions') THEN\n"
        "        EXECUTE 'GRANT USAGE ON SCHEMA extensions TO __ROLE__';\n"
        "    END IF;\n"
        "END $$;"
    )
    return template.replace("__ROLE__", APP_ROLE)


def _data_api_lockdown_block() -> str:
    """Revoke all privileges on every application table from Supabase Data API roles."""
    lines = ["DO $$", "BEGIN"]
    for role in ("anon", "authenticated"):
        lines.append(
            f"    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN"  # noqa: S608
        )
        for table in TENANT_TABLES:
            lines.append(f"        REVOKE ALL PRIVILEGES ON TABLE {table} FROM {role};")
        lines.append("    END IF;")
    lines.append("END $$;")
    return "\n".join(lines)


def postgres_ddl_statements(
    *,
    embedding_dim: int = DEFAULT_MIGRATION_EMBEDDING_DIM,
    use_pgvector: bool = True,
    schema: str | None = None,
    include_extension: bool = True,
) -> list[str]:
    """Return the exact ordered list of idempotent PostgreSQL DDL statements."""
    if embedding_dim < 2:
        raise ValueError(f"embedding_dim must be >= 2 (got {embedding_dim})")
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    stmts: list[str] = []

    if use_pgvector and include_extension:
        stmts.append("CREATE EXTENSION IF NOT EXISTS vector;")

    stmts.append(_app_role_block())

    for table in metadata.sorted_tables:
        ddl = str(CreateTable(table, if_not_exists=True).compile(dialect=dialect)).strip()
        stmts.append(f"{ddl};")
        for index in sorted(table.indexes, key=lambda idx: idx.name or ""):
            idx_ddl = str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect)).strip()
            stmts.append(f"{idx_ddl};")

    stmts.append(
        "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS tsv tsvector GENERATED ALWAYS AS "
        "(to_tsvector('english', coalesce(heading, '') || ' ' || text)) STORED;"
    )
    stmts.append("CREATE INDEX IF NOT EXISTS ix_chunks_tsv ON chunks USING gin (tsv);")

    if use_pgvector:
        # VERIFY: requires pgvector; dimension is fixed per column.
        stmts.append(
            "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS "
            f"embedding_vec vector({int(embedding_dim)});"
        )
        stmts.append(
            "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw ON chunks "
            "USING hnsw (embedding_vec vector_cosine_ops);"
        )

    for table_name in TENANT_TABLES:
        stmts.append(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
        stmts.append(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
        stmts.append(f"DROP POLICY IF EXISTS tenant_isolation ON {table_name};")
        stmts.append(
            f"CREATE POLICY tenant_isolation ON {table_name} "
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true));"
        )
        stmts.append(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table_name} TO {APP_ROLE};")

    # Audit log is append-only for the application role.
    stmts.append(f"REVOKE UPDATE, DELETE ON audit_log FROM {APP_ROLE};")
    stmts.append(_data_api_lockdown_block())

    if schema:
        stmts.append(f"GRANT USAGE ON SCHEMA {schema} TO {APP_ROLE};")

    return stmts


def render_postgres_ddl(
    *,
    embedding_dim: int = DEFAULT_MIGRATION_EMBEDDING_DIM,
    use_pgvector: bool = True,
    schema: str | None = None,
    include_extension: bool = True,
) -> str:
    """Render the full idempotent migration SQL from `postgres_ddl_statements()`."""
    header = (
        "-- Generated by aiplatform.db.postgres_ddl.render_postgres_ddl.\n"
        f"-- embedding_dim={int(embedding_dim)} use_pgvector={use_pgvector}\n"
        "-- Do not edit by hand; regenerate via:\n"
        "--   AIPLATFORM_EMBEDDING_DIM=1536 python -m aiplatform.cli init-db "
        "--emit-sql supabase/migrations/0001_init.sql\n"
    )
    body = "\n\n".join(
        postgres_ddl_statements(
            embedding_dim=embedding_dim,
            use_pgvector=use_pgvector,
            schema=schema,
            include_extension=include_extension,
        )
    )
    return f"{header}\n{body}\n"


def create_postgres_schema(
    engine: Engine, *, embedding_dim: int, use_pgvector: bool, schema: str | None = None
) -> None:
    """Create tables, tsvector index, RLS policies, grants, Data API revokes, and pgvector."""
    stmts = postgres_ddl_statements(
        embedding_dim=embedding_dim,
        use_pgvector=use_pgvector,
        schema=schema,
        include_extension=False,
    )
    with engine.begin() as conn:
        for stmt in stmts:
            conn.execute(sa.text(stmt))
    if use_pgvector:
        verify_embedding_dim(engine, embedding_dim)
