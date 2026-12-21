"""Production adapter: Postgres 16 (+ pgvector when installed).

- ACL, tenant scoping and full-text search run inside SQL; Row-Level Security is defense in depth.
- Vector search uses pgvector (`<=>`) when the extension exists (UNVERIFIED in the sandbox) and
  otherwise a brute-force cosine over the ACL-filtered rows (VERIFIED). Which one is active is
  exposed as `vector_backend`.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.engine import make_engine
from aiplatform.db.postgres_ddl import (
    APP_ROLE,
    create_postgres_schema,
    detect_pgvector,
    verify_embedding_dim,
    verify_embedding_vector_dim,
)
from aiplatform.retrieval.bm25 import tokenize
from aiplatform.retrieval.sql_repo import SqlKnowledgeRepository, row_to_chunk
from aiplatform.retrieval.sqlite_repo import cosine
from aiplatform.retrieval.types import AccessFilter, ScoredChunk


class PostgresKnowledgeRepository(SqlKnowledgeRepository):
    name = "postgres"

    def __init__(
        self,
        engine: Engine,
        *,
        embedding_dim: int,
        use_pgvector: bool | None = None,
        app_role: str | None = APP_ROLE,
        create_schema: bool = True,
        schema: str | None = None,
    ) -> None:
        if engine.dialect.name != "postgresql":
            raise ValueError("PostgresKnowledgeRepository needs a PostgreSQL engine")
        super().__init__(engine)
        self.embedding_dim = embedding_dim
        self._app_role = app_role
        self.vector_backend = "python"
        if use_pgvector is None:
            use_pgvector = detect_pgvector(engine)
        if create_schema:
            create_postgres_schema(
                engine, embedding_dim=embedding_dim, use_pgvector=use_pgvector, schema=schema
            )
        if use_pgvector:
            verify_embedding_dim(engine, embedding_dim)
            self.vector_backend = "pgvector"

    # ---- testing helper ---------------------------------------------------------
    @classmethod
    def for_testing(cls, dsn: str, *, embedding_dim: int = 64) -> PostgresKnowledgeRepository:
        """Create an isolated schema per instance. `drop_all` removes it."""
        schema = f"t_{uuid.uuid4().hex[:10]}"
        admin = sa.create_engine(dsn)
        with admin.begin() as conn:
            conn.execute(sa.text(f"CREATE SCHEMA {schema}"))
        admin.dispose()
        engine = sa.create_engine(dsn, connect_args={"options": f"-csearch_path={schema}"})
        repo = cls(engine, embedding_dim=embedding_dim, schema=schema)
        repo._test_schema = schema  # type: ignore[attr-defined]
        repo._test_dsn = dsn  # type: ignore[attr-defined]
        return repo

    def drop_all(self) -> None:
        schema = getattr(self, "_test_schema", None)
        dsn = getattr(self, "_test_dsn", None)
        self.engine.dispose()
        if schema and dsn:
            admin = sa.create_engine(dsn)
            with admin.begin() as conn:
                conn.execute(sa.text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            admin.dispose()

    # ---- RLS plumbing -------------------------------------------------------------
    def _prepare(self, conn: Connection) -> None:
        if self._app_role:
            conn.execute(sa.text(f"SET LOCAL ROLE {self._app_role}"))

    def _scope(self, conn: Connection, tenant_id: str) -> None:
        conn.execute(sa.text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})

    def _after_chunks(self, conn: Connection, tenant_id: str, doc_id: str) -> None:
        if self.vector_backend != "pgvector":
            return
        # VERIFY: JSON array text is accepted by the vector input function.
        conn.execute(
            sa.text(
                "UPDATE chunks SET embedding_vec = (embedding::text)::vector "
                "WHERE tenant_id = :t AND doc_id = :d AND embedding_vec IS NULL"
            ),
            {"t": tenant_id, "d": doc_id},
        )

    # ---- search -------------------------------------------------------------------
    async def search_vector(
        self, access: AccessFilter, query_embedding: Sequence[float], k: int
    ) -> list[ScoredChunk]:
        if self.vector_backend == "pgvector":
            verify_embedding_vector_dim(query_embedding, self.embedding_dim)
            return await self._search_pgvector(access, query_embedding, k)

        def work(conn: Connection) -> list[ScoredChunk]:
            self._scope(conn, access.tenant_id)
            rows = conn.execute(self._visible_select(access)).all()
            scored = [
                ScoredChunk(
                    chunk=row_to_chunk(r), vector_score=cosine(query_embedding, r.embedding)
                )
                for r in rows
            ]
            scored.sort(key=lambda s: (-(s.vector_score or 0.0), s.chunk.chunk_id))
            return scored[:k]

        return await self._run(work)

    async def _search_pgvector(
        self, access: AccessFilter, query_embedding: Sequence[float], k: int
    ) -> list[ScoredChunk]:
        # VERIFY: pgvector cosine distance operator and CAST of a text literal to vector.
        qv = "[" + ",".join(repr(float(x)) for x in query_embedding) + "]"

        def work(conn: Connection) -> list[ScoredChunk]:
            self._scope(conn, access.tenant_id)
            distance: Any = sa.literal_column("chunks.embedding_vec").op("<=>")(
                sa.text("CAST(:qv AS vector)")
            )
            stmt = (
                self._visible_select(access)
                .add_columns((1 - distance).label("vector_score"))
                .order_by(distance, sa.column("chunk_id"))
                .limit(k)
            )
            rows = conn.execute(stmt, {"qv": qv}).all()
            return [
                ScoredChunk(chunk=row_to_chunk(r), vector_score=float(r.vector_score)) for r in rows
            ]

        return await self._run(work)

    async def search_text(
        self,
        access: AccessFilter,
        query: str,
        k: int,
        query_embedding: Sequence[float] | None = None,
    ) -> list[ScoredChunk]:
        terms = list(dict.fromkeys(tokenize(query)))  # alphanumeric only: safe for to_tsquery
        if not terms:
            return []
        ts_query = " | ".join(terms)

        def work(conn: Connection) -> list[ScoredChunk]:
            self._scope(conn, access.tenant_id)
            tsq = sa.func.to_tsquery("english", ts_query)
            tsv: Any = sa.literal_column("chunks.tsv")
            rank = sa.func.ts_rank_cd(tsv, tsq)
            stmt: Any = (
                self._visible_select(access)
                .add_columns(rank.label("text_score"))
                .where(tsv.op("@@")(tsq))
                .order_by(sa.desc(rank), sa.column("chunk_id"))
                .limit(k)
            )
            rows = conn.execute(stmt).all()
            return [
                ScoredChunk(
                    chunk=row_to_chunk(r),
                    text_score=float(r.text_score),
                    vector_score=cosine(query_embedding, r.embedding) if query_embedding else None,
                )
                for r in rows
            ]

        return await self._run(work)


def engine_from_dsn(dsn: str) -> Engine:
    return make_engine(dsn)
