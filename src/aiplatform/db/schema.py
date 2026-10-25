"""Portable relational schema (SQLAlchemy Core). tenant_id is on every table and in every key.

The Postgres adapter layers Row-Level Security, a tsvector index and (when available) a pgvector
column on top of this schema (see db/postgres_ddl.py).
"""

from __future__ import annotations

import sqlalchemy as sa

metadata = sa.MetaData()

documents = sa.Table(
    "documents",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("doc_id", sa.String(64), nullable=False),
    sa.Column("collection", sa.String(128), nullable=False),
    sa.Column("source", sa.String(512), nullable=False),
    sa.Column("title", sa.String(512), nullable=False, server_default=""),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "doc_id"),
    sa.UniqueConstraint("tenant_id", "source", name="uq_documents_tenant_source"),
)

chunks = sa.Table(
    "chunks",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("chunk_id", sa.String(64), nullable=False),
    sa.Column("doc_id", sa.String(64), nullable=False),
    sa.Column("collection", sa.String(128), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("heading", sa.String(512), nullable=False, server_default=""),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("embedding", sa.JSON, nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "chunk_id"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "doc_id"],
        ["documents.tenant_id", "documents.doc_id"],
        ondelete="CASCADE",
    ),
)
sa.Index("ix_chunks_tenant_doc", chunks.c.tenant_id, chunks.c.doc_id)
sa.Index("ix_chunks_tenant_collection", chunks.c.tenant_id, chunks.c.collection)

chunk_roles = sa.Table(
    "chunk_roles",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("chunk_id", sa.String(64), nullable=False),
    sa.Column("role", sa.String(64), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "chunk_id", "role"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "chunk_id"],
        ["chunks.tenant_id", "chunks.chunk_id"],
        ondelete="CASCADE",
    ),
)
sa.Index("ix_chunk_roles_lookup", chunk_roles.c.tenant_id, chunk_roles.c.role)

ingest_jobs = sa.Table(
    "ingest_jobs",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("job_id", sa.String(64), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("source_root", sa.String(512), nullable=False),
    sa.Column("report", sa.JSON, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("tenant_id", "job_id"),
)

corpus_state = sa.Table(
    "corpus_state",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("version", sa.Integer, nullable=False, server_default="0"),
    sa.PrimaryKeyConstraint("tenant_id"),
)

TENANT_TABLES = ("documents", "chunks", "chunk_roles", "ingest_jobs", "corpus_state")
