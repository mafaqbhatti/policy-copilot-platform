"""Ingestion pipeline and background job service (layer 03).

Flow per run: connector scan -> parse -> poison scan -> chunk -> embed (batched, through the LLM
gateway) -> idempotent upsert by hash -> deletion propagation. A document whose parse fails keeps
its previous indexed version; a quarantined document is removed from the index.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Sequence

from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.types import LLMError
from aiplatform.observability.logging import get_logger
from aiplatform.observability.tracing import Observability
from aiplatform.retrieval.base import KnowledgeRepository
from aiplatform.retrieval.chunker import RawChunk, chunk_sections
from aiplatform.retrieval.connector import Connector, SourceDocument
from aiplatform.retrieval.parsers import ParseError, parse_document
from aiplatform.retrieval.scan import scan_document, strip_invisible
from aiplatform.retrieval.types import (
    ChunkInput,
    DocumentInput,
    IngestJob,
    IngestReport,
    JobStatus,
)

log = get_logger("ingest")

PIPELINE_VERSION = "1"


class IngestPipeline:
    def __init__(
        self,
        repo: KnowledgeRepository,
        llm: LLMClient,
        *,
        embedding_model: str,
        chunk_size: int,
        chunk_overlap: int,
        batch_size: int = 32,
        max_pdf_pages: int = 300,
        obs: Observability | None = None,
    ) -> None:
        self._repo = repo
        self._llm = llm
        self._model = embedding_model
        self._size = chunk_size
        self._overlap = overlap_checked(chunk_size, chunk_overlap)
        self._batch = batch_size
        self._max_pages = max_pdf_pages
        self._obs = obs or Observability()

    def _doc_hash(self, text: str, doc: SourceDocument) -> str:
        """Hash of indexed content AND everything that changes what is indexed or who may see it,
        so ACL, collection or chunking-config changes re-index while a no-op re-run does nothing."""
        fingerprint = "\x00".join(
            [
                PIPELINE_VERSION,
                str(self._size),
                str(self._overlap),
                self._model,
                doc.collection,
                ",".join(sorted(doc.allowed_roles)),
                text,
            ]
        )
        return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()

    async def _embed(self, chunks: Sequence[RawChunk]) -> list[list[float]]:
        vectors: list[list[float]] = []
        texts = [f"{c.heading}\n{c.text}".strip() for c in chunks]
        for i in range(0, len(texts), self._batch):
            batch = texts[i : i + self._batch]
            resp = await self._llm.embed(batch, model=self._model)
            if len(resp.vectors) != len(batch):
                raise ValueError("embedding count mismatch")
            vectors.extend(resp.vectors)
        return vectors

    async def run(
        self, tenant_id: str, connector: Connector, *, report: IngestReport | None = None
    ) -> IngestReport:
        report = report or IngestReport()
        with self._obs.span("ingest.run", {"tenant_id": tenant_id}):
            listing = await asyncio.to_thread(connector.scan)
            report.errors.extend(listing.errors)
            report.seen = len(listing.documents)
            existing = await self._repo.list_sources(tenant_id)
            quarantined: set[str] = set()

            for doc in listing.documents:
                try:
                    await self._ingest_one(tenant_id, doc, existing, report, quarantined)
                except (ParseError, ValueError) as exc:
                    report.errors.append({"source": doc.source, "error": f"parse: {exc}"})
                except LLMError as exc:
                    report.errors.append(
                        {"source": doc.source, "error": f"embedding failed: {type(exc).__name__}"}
                    )

            prefix = connector.source_prefix
            stale = {
                s
                for s in existing
                if s.startswith(prefix) and (s not in listing.present_sources or s in quarantined)
            }
            for source in sorted(stale):
                if await self._repo.delete_document(tenant_id, source):
                    report.deleted += 1
        return report

    async def _ingest_one(
        self,
        tenant_id: str,
        doc: SourceDocument,
        existing: dict[str, str],
        report: IngestReport,
        quarantined: set[str],
    ) -> None:
        fallback = doc.source.rsplit("/", 1)[-1]
        parsed = await asyncio.to_thread(
            parse_document,
            doc.suffix,
            doc.data,
            fallback_title=fallback,
            max_pdf_pages=self._max_pages,
        )
        verdict = scan_document(parsed.visible_text(), parsed.hidden_text)
        if verdict.quarantine:
            quarantined.add(doc.source)
            report.quarantined.append({"source": doc.source, "rules": verdict.rule_ids})
            log.warning(
                "document quarantined",
                extra={"event": "doc_quarantined", "rule_id": ",".join(verdict.rule_ids)},
            )
            return
        sections = [
            s.model_copy(
                update={"text": strip_invisible(s.text), "heading": strip_invisible(s.heading)}
            )
            for s in parsed.sections
        ]
        raw_chunks = chunk_sections(sections, size=self._size, overlap=self._overlap)
        if not raw_chunks:
            report.errors.append({"source": doc.source, "error": "no extractable text"})
            return
        full_text = "\n\n".join(c.text for c in raw_chunks)
        doc_hash = self._doc_hash(full_text, doc)
        if existing.get(doc.source) == doc_hash:
            report.unchanged += 1
            return
        vectors = await self._embed(raw_chunks)
        title = strip_invisible(parsed.title) or fallback
        result = await self._repo.upsert_document(
            tenant_id,
            DocumentInput(
                source=doc.source,
                collection=doc.collection,
                title=title,
                content_hash=doc_hash,
                allowed_roles=doc.allowed_roles,
                chunks=[
                    ChunkInput(
                        ordinal=i,
                        heading=c.heading,
                        text=c.text,
                        content_hash=c.content_hash,
                        embedding=v,
                    )
                    for i, (c, v) in enumerate(zip(raw_chunks, vectors, strict=True))
                ],
            ),
        )
        if result.outcome == "created":
            report.created += 1
        elif result.outcome == "updated":
            report.updated += 1
        else:
            report.unchanged += 1


def overlap_checked(size: int, overlap: int) -> int:
    if not 0 <= overlap < size // 2:
        raise ValueError("overlap must be >= 0 and less than half the chunk size")
    return overlap


class IngestService:
    """Runs ingestion as background jobs with persisted status; one running job per tenant."""

    def __init__(self, repo: KnowledgeRepository, pipeline: IngestPipeline) -> None:
        self._repo = repo
        self._pipeline = pipeline
        self._tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def start(self, tenant_id: str, connector: Connector) -> IngestJob:
        job_id = uuid.uuid4().hex
        job = await self._repo.create_job(tenant_id, job_id, "connector")
        self._tasks[(tenant_id, job_id)] = asyncio.create_task(
            self._run(tenant_id, job_id, connector)
        )
        return job

    async def _run(self, tenant_id: str, job_id: str, connector: Connector) -> None:
        lock = self._locks.setdefault(tenant_id, asyncio.Lock())
        report = IngestReport()
        async with lock:
            await self._repo.update_job(tenant_id, job_id, status="running", report=report)
            status: JobStatus = "succeeded"
            try:
                await self._pipeline.run(tenant_id, connector, report=report)
                processed = report.created + report.updated + report.unchanged + report.deleted
                if report.errors and report.seen > 0 and processed == 0:
                    status = "failed"
            except Exception:
                log.exception("ingest job crashed", extra={"event": "ingest_crash"})
                report.errors.append({"source": "*", "error": "internal error"})
                status = "failed"
            await self._repo.update_job(tenant_id, job_id, status=status, report=report)

    async def wait(self, tenant_id: str, job_id: str) -> IngestJob | None:
        task = self._tasks.get((tenant_id, job_id))
        if task is not None:
            await task
        return await self._repo.get_job(tenant_id, job_id)
