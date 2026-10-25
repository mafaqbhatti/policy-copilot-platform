"""Knowledge repository interface.

Every adapter must pass tests/contract/test_knowledge_contract.py.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from aiplatform.retrieval.types import (
    AccessFilter,
    DocumentInput,
    IngestJob,
    IngestReport,
    JobStatus,
    ScoredChunk,
    UpsertResult,
)


class KnowledgeRepository(Protocol):
    name: str

    async def upsert_document(self, tenant_id: str, doc: DocumentInput) -> UpsertResult:
        """Idempotent by content hash: unchanged content is a no-op (and does not bump versions)."""
        ...

    async def delete_document(self, tenant_id: str, source: str) -> bool:
        """Delete a document and, by cascade, its chunks and role rows."""
        ...

    async def list_sources(self, tenant_id: str) -> dict[str, str]:
        """Return {source: content_hash} for deletion propagation."""
        ...

    async def search_vector(
        self, access: AccessFilter, query_embedding: Sequence[float], k: int
    ) -> list[ScoredChunk]: ...

    async def search_text(
        self,
        access: AccessFilter,
        query: str,
        k: int,
        query_embedding: Sequence[float] | None = None,
    ) -> list[ScoredChunk]:
        """Lexical search. When query_embedding is given, hits also carry vector_score so the
        relevance threshold can be applied uniformly."""
        ...

    async def corpus_version(self, tenant_id: str) -> int:
        """Monotonic per-tenant counter; part of the cache key in layer 10."""
        ...

    async def count_chunks(self, tenant_id: str) -> int: ...

    async def create_job(self, tenant_id: str, job_id: str, source_root: str) -> IngestJob: ...

    async def update_job(
        self, tenant_id: str, job_id: str, *, status: JobStatus, report: IngestReport
    ) -> None: ...

    async def get_job(self, tenant_id: str, job_id: str) -> IngestJob | None: ...
