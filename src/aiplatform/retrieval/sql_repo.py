"""Shared SQL logic for the knowledge repositories (SQLite dev adapter, Postgres production).

Every statement is tenant-scoped. The ACL filter is a WHERE clause inside the same SELECT that
fetches chunks; nothing is filtered after retrieval. All values are bound parameters.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.engine import Connection, Engine

from aiplatform.db.engine import engine_guard
from aiplatform.db.schema import chunk_roles, chunks, corpus_state, documents, ingest_jobs
from aiplatform.retrieval.types import (
    AccessFilter,
    Chunk,
    DocumentInput,
    IngestJob,
    IngestReport,
    JobStatus,
    ScoredChunk,
    UpsertResult,
)

T = TypeVar("T")


def doc_id_for(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:20]


def chunk_id_for(doc_id: str, content_hash: str, ordinal: int) -> str:
    return hashlib.sha256(f"{doc_id}:{content_hash}:{ordinal}".encode()).hexdigest()[:24]


def acl_clause(access: AccessFilter) -> sa.ColumnElement[bool]:
    """The one place that decides chunk visibility. Used by every search query."""
    if not access.roles or (access.collections is not None and not access.collections):
        return sa.false()
    clause: sa.ColumnElement[bool] = chunks.c.tenant_id == access.tenant_id
    if access.collections is not None:
        clause = sa.and_(clause, chunks.c.collection.in_(sorted(access.collections)))
    has_role = (
        sa.select(sa.literal(1))
        .where(
            chunk_roles.c.tenant_id == chunks.c.tenant_id,
            chunk_roles.c.chunk_id == chunks.c.chunk_id,
            chunk_roles.c.role.in_(sorted(access.roles)),
        )
        .exists()
    )
    return sa.and_(clause, has_role)


def row_to_chunk(row: Any) -> Chunk:
    return Chunk(
        tenant_id=row.tenant_id,
        chunk_id=row.chunk_id,
        doc_id=row.doc_id,
        collection=row.collection,
        source=row.source,
        title=row.title,
        heading=row.heading,
        ordinal=row.ordinal,
        text=row.text,
    )


class SqlKnowledgeRepository:
    """Base class; subclasses implement search_vector and search_text."""

    name = "sql"

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # ---- plumbing ---------------------------------------------------------
    async def _run(self, fn: Callable[[Connection], T]) -> T:
        def work() -> T:
            with engine_guard(self.engine), self.engine.begin() as conn:
                self._prepare(conn)
                return fn(conn)

        return await asyncio.to_thread(work)

    def _prepare(self, conn: Connection) -> None:
        """Hook: Postgres sets the tenant for Row-Level Security here."""

    def _scope(self, conn: Connection, tenant_id: str) -> None:
        """Hook: Postgres binds app.tenant_id for RLS before tenant-scoped statements."""

    def _after_chunks(self, conn: Connection, tenant_id: str, doc_id: str) -> None:
        """Hook: Postgres populates its pgvector column here."""

    def _on_conflict_bump(self, conn: Connection, tenant_id: str) -> None:
        d = self.engine.dialect.name
        insert_fn = postgresql.insert if d == "postgresql" else sqlite_dialect.insert
        stmt = insert_fn(corpus_state).values(tenant_id=tenant_id, version=1)
        stmt = stmt.on_conflict_do_update(
            index_elements=[corpus_state.c.tenant_id],
            set_={"version": corpus_state.c.version + 1},
        )
        conn.execute(stmt)

    def _visible_select(self, access: AccessFilter) -> sa.Select[Any]:
        return (
            sa.select(
                chunks.c.tenant_id,
                chunks.c.chunk_id,
                chunks.c.doc_id,
                chunks.c.collection,
                chunks.c.ordinal,
                chunks.c.heading,
                chunks.c.text,
                chunks.c.embedding,
                documents.c.source,
                documents.c.title,
            )
            .select_from(
                chunks.join(
                    documents,
                    sa.and_(
                        documents.c.tenant_id == chunks.c.tenant_id,
                        documents.c.doc_id == chunks.c.doc_id,
                    ),
                )
            )
            .where(acl_clause(access))
        )

    # ---- documents ----------------------------------------------------------
    async def upsert_document(self, tenant_id: str, doc: DocumentInput) -> UpsertResult:
        def work(conn: Connection) -> UpsertResult:
            self._scope(conn, tenant_id)
            doc_id = doc_id_for(doc.source)
            now = datetime.now(UTC)
            existing = conn.execute(
                sa.select(
                    documents.c.content_hash, documents.c.collection, documents.c.version
                ).where(documents.c.tenant_id == tenant_id, documents.c.doc_id == doc_id)
            ).first()
            if existing is not None and existing.content_hash == doc.content_hash:
                current_roles = {
                    r.role
                    for r in conn.execute(
                        sa.select(chunk_roles.c.role)
                        .select_from(
                            chunk_roles.join(
                                chunks,
                                sa.and_(
                                    chunks.c.tenant_id == chunk_roles.c.tenant_id,
                                    chunks.c.chunk_id == chunk_roles.c.chunk_id,
                                ),
                            )
                        )
                        .where(chunks.c.tenant_id == tenant_id, chunks.c.doc_id == doc_id)
                        .distinct()
                    )
                }
                if existing.collection == doc.collection and current_roles == set(
                    doc.allowed_roles
                ):
                    return UpsertResult(outcome="unchanged", doc_id=doc_id)
            if existing is None:
                version = 1
                conn.execute(
                    sa.insert(documents).values(
                        tenant_id=tenant_id,
                        doc_id=doc_id,
                        collection=doc.collection,
                        source=doc.source,
                        title=doc.title,
                        version=version,
                        content_hash=doc.content_hash,
                        created_at=now,
                        updated_at=now,
                    )
                )
                outcome = "created"
            else:
                version = existing.version + (1 if existing.content_hash != doc.content_hash else 0)
                conn.execute(
                    sa.update(documents)
                    .where(documents.c.tenant_id == tenant_id, documents.c.doc_id == doc_id)
                    .values(
                        collection=doc.collection,
                        title=doc.title,
                        version=version,
                        content_hash=doc.content_hash,
                        updated_at=now,
                    )
                )
                conn.execute(
                    sa.delete(chunks).where(
                        chunks.c.tenant_id == tenant_id, chunks.c.doc_id == doc_id
                    )
                )
                outcome = "updated"
            roles = sorted(doc.allowed_roles)
            for c in doc.chunks:
                cid = chunk_id_for(doc_id, doc.content_hash, c.ordinal)
                conn.execute(
                    sa.insert(chunks).values(
                        tenant_id=tenant_id,
                        chunk_id=cid,
                        doc_id=doc_id,
                        collection=doc.collection,
                        ordinal=c.ordinal,
                        heading=c.heading,
                        text=c.text,
                        content_hash=c.content_hash,
                        embedding=c.embedding,
                    )
                )
                if roles:
                    conn.execute(
                        sa.insert(chunk_roles),
                        [{"tenant_id": tenant_id, "chunk_id": cid, "role": r} for r in roles],
                    )
            self._after_chunks(conn, tenant_id, doc_id)
            self._on_conflict_bump(conn, tenant_id)
            return UpsertResult(outcome=outcome, doc_id=doc_id)

        return await self._run(work)

    async def delete_document(self, tenant_id: str, source: str) -> bool:
        def work(conn: Connection) -> bool:
            self._scope(conn, tenant_id)
            res = conn.execute(
                sa.delete(documents).where(
                    documents.c.tenant_id == tenant_id, documents.c.source == source
                )
            )
            deleted = res.rowcount > 0
            if deleted:
                self._on_conflict_bump(conn, tenant_id)
            return deleted

        return await self._run(work)

    async def list_sources(self, tenant_id: str) -> dict[str, str]:
        def work(conn: Connection) -> dict[str, str]:
            self._scope(conn, tenant_id)
            rows = conn.execute(
                sa.select(documents.c.source, documents.c.content_hash).where(
                    documents.c.tenant_id == tenant_id
                )
            )
            return {r.source: r.content_hash for r in rows}

        return await self._run(work)

    async def corpus_version(self, tenant_id: str) -> int:
        def work(conn: Connection) -> int:
            self._scope(conn, tenant_id)
            row = conn.execute(
                sa.select(corpus_state.c.version).where(corpus_state.c.tenant_id == tenant_id)
            ).first()
            return int(row.version) if row else 0

        return await self._run(work)

    async def count_chunks(self, tenant_id: str) -> int:
        def work(conn: Connection) -> int:
            self._scope(conn, tenant_id)
            return int(
                conn.execute(
                    sa.select(sa.func.count())
                    .select_from(chunks)
                    .where(chunks.c.tenant_id == tenant_id)
                ).scalar_one()
            )

        return await self._run(work)

    # ---- jobs -------------------------------------------------------------------
    async def create_job(self, tenant_id: str, job_id: str, source_root: str) -> IngestJob:
        now = datetime.now(UTC)

        def work(conn: Connection) -> None:
            self._scope(conn, tenant_id)
            conn.execute(
                sa.insert(ingest_jobs).values(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    status="queued",
                    source_root=source_root,
                    report=IngestReport().model_dump(),
                    created_at=now,
                )
            )

        await self._run(work)
        return IngestJob(
            tenant_id=tenant_id,
            job_id=job_id,
            status="queued",
            source_root=source_root,
            created_at=now,
        )

    async def update_job(
        self, tenant_id: str, job_id: str, *, status: JobStatus, report: IngestReport
    ) -> None:
        finished = datetime.now(UTC) if status in {"succeeded", "failed"} else None

        def work(conn: Connection) -> None:
            self._scope(conn, tenant_id)
            conn.execute(
                sa.update(ingest_jobs)
                .where(ingest_jobs.c.tenant_id == tenant_id, ingest_jobs.c.job_id == job_id)
                .values(status=status, report=report.model_dump(), finished_at=finished)
            )

        await self._run(work)

    async def get_job(self, tenant_id: str, job_id: str) -> IngestJob | None:
        def work(conn: Connection) -> IngestJob | None:
            self._scope(conn, tenant_id)
            row = conn.execute(
                sa.select(ingest_jobs).where(
                    ingest_jobs.c.tenant_id == tenant_id, ingest_jobs.c.job_id == job_id
                )
            ).first()
            if row is None:
                return None
            return IngestJob(
                tenant_id=row.tenant_id,
                job_id=row.job_id,
                status=row.status,
                source_root=row.source_root,
                report=IngestReport.model_validate(row.report),
                created_at=row.created_at,
                finished_at=row.finished_at,
            )

        return await self._run(work)

    # ---- search (adapter-specific) ----------------------------------------------
    async def search_vector(
        self, access: AccessFilter, query_embedding: Sequence[float], k: int
    ) -> list[ScoredChunk]:
        raise NotImplementedError

    async def search_text(
        self,
        access: AccessFilter,
        query: str,
        k: int,
        query_embedding: Sequence[float] | None = None,
    ) -> list[ScoredChunk]:
        raise NotImplementedError
