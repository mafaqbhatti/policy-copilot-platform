"""Types for ingestion and retrieval (layer 03)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class AccessFilter(BaseModel, frozen=True):
    """Who is asking. Applied INSIDE the SQL query, never after retrieval.

    A chunk is visible only if: tenant matches AND (collections is None or the chunk's collection
    is allowed) AND the chunk lists at least one of the caller's roles. Chunks with no roles are
    visible to nobody (deny by default).
    """

    tenant_id: str
    roles: frozenset[str]
    collections: frozenset[str] | None = None


class ChunkInput(BaseModel):
    ordinal: int
    heading: str = ""
    text: str
    content_hash: str
    embedding: list[float]


class DocumentInput(BaseModel):
    source: str
    collection: str
    title: str = ""
    content_hash: str
    allowed_roles: frozenset[str]
    chunks: list[ChunkInput]


class Chunk(BaseModel):
    tenant_id: str
    chunk_id: str
    doc_id: str
    collection: str
    source: str
    title: str
    heading: str
    ordinal: int
    text: str


class ScoredChunk(BaseModel):
    chunk: Chunk
    vector_score: float | None = None  # cosine similarity in [-1, 1]
    text_score: float | None = None
    rrf_score: float = 0.0


UpsertOutcome = Literal["created", "updated", "unchanged"]


class UpsertResult(BaseModel):
    outcome: UpsertOutcome
    doc_id: str


JobStatus = Literal["queued", "running", "succeeded", "failed"]


class IngestReport(BaseModel):
    seen: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    quarantined: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class IngestJob(BaseModel):
    tenant_id: str
    job_id: str
    status: JobStatus
    source_root: str
    report: IngestReport = Field(default_factory=IngestReport)
    created_at: datetime
    finished_at: datetime | None = None
