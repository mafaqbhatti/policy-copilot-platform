"""Types for ingestion and retrieval (layer 03)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class AccessFilter(BaseModel, frozen=True):
    """Who is asking. Applied INSIDE the SQL query, never after retrieval.

    A chunk is visible only if: tenant matches AND (collections is None or the chunk's collection
    is allowed) AND the chunk lists at least one of the caller's roles. Chunks with no roles are
    visible to nobody (deny by default).
    """

    tenant_id: str
    roles: frozenset[str]
    collections: frozenset[str] | None = None

    @field_validator("tenant_id")
    @classmethod
    def _tenant_clean(cls, value: str) -> str:
        if not value or "\x00" in value:
            raise ValueError("invalid tenant id")
        return value

    @field_validator("roles")
    @classmethod
    def _roles_clean(cls, value: frozenset[str]) -> frozenset[str]:
        # A role containing NUL can never equal a stored role; drop it rather than let the
        # database driver raise on it.
        return frozenset(r for r in value if "\x00" not in r)

    @field_validator("collections")
    @classmethod
    def _collections_clean(cls, value: frozenset[str] | None) -> frozenset[str] | None:
        return None if value is None else frozenset(c for c in value if "\x00" not in c)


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
