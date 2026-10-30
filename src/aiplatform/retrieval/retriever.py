"""Hybrid retrieval: vector + full-text, fused with reciprocal rank fusion (RRF).

The ACL filter is part of each repository query (see sql_repo.acl_clause); this module never
filters by role itself. The relevance gate uses cosine similarity (D-013) because RRF scores are
rank-based and not comparable across queries.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, Field

from aiplatform.gateway.base import LLMClient
from aiplatform.observability.tracing import Observability, set_attribute
from aiplatform.retrieval.base import KnowledgeRepository
from aiplatform.retrieval.types import AccessFilter, ScoredChunk


class Reranker(Protocol):
    """Optional second-stage ranker. Must return a permutation/subset of its input."""

    async def rerank(self, query: str, candidates: Sequence[ScoredChunk]) -> list[ScoredChunk]: ...


class RetrievalResult(BaseModel):
    retrieval_id: str
    query_hash_hint: str = ""  # never the raw query
    chunks: list[ScoredChunk] = Field(default_factory=list)
    below_threshold: bool = True
    best_vector_score: float | None = None
    corpus_version: int = 0
    candidates_considered: int = 0

    def chunk_ids(self) -> frozenset[str]:
        return frozenset(c.chunk.chunk_id for c in self.chunks)


def rrf_fuse(rankings: Sequence[Sequence[str]], *, k: int = 60) -> dict[str, float]:
    """Reciprocal rank fusion: score(id) = sum over lists of 1 / (k + rank), rank starting at 1."""
    if k < 1:
        raise ValueError("rrf k must be >= 1")
    scores: dict[str, float] = {}
    for ranking in rankings:
        seen: set[str] = set()
        for rank, item in enumerate(ranking, start=1):
            if item in seen:  # a duplicate within one list counts once
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


class Retriever:
    def __init__(
        self,
        repo: KnowledgeRepository,
        llm: LLMClient,
        *,
        embedding_model: str,
        top_k: int,
        candidates: int,
        min_score: float,
        rrf_k: int = 60,
        reranker: Reranker | None = None,
        obs: Observability | None = None,
    ) -> None:
        if top_k < 1 or candidates < top_k:
            raise ValueError("need 1 <= top_k <= candidates")
        if not -1.0 <= min_score <= 1.0:
            raise ValueError("min_score is a cosine similarity in [-1, 1]")
        self._repo = repo
        self._llm = llm
        self._model = embedding_model
        self._top_k = top_k
        self._candidates = candidates
        self._min_score = min_score
        self._rrf_k = rrf_k
        self._reranker = reranker
        self._obs = obs or Observability()

    async def retrieve(self, access: AccessFilter, query: str) -> RetrievalResult:
        with self._obs.span("rag.retrieve", {"tenant_id": access.tenant_id}) as span:
            embedding = (await self._llm.embed([query], model=self._model)).vectors[0]
            by_vector = await self._repo.search_vector(access, embedding, self._candidates)
            by_text = await self._repo.search_text(access, query, self._candidates, embedding)

            merged: dict[str, ScoredChunk] = {}
            for hit in [*by_vector, *by_text]:
                cid = hit.chunk.chunk_id
                current = merged.get(cid)
                if current is None:
                    merged[cid] = hit.model_copy()
                else:
                    current.vector_score = (
                        current.vector_score
                        if current.vector_score is not None
                        else hit.vector_score
                    )
                    current.text_score = (
                        current.text_score if current.text_score is not None else hit.text_score
                    )
            fused = rrf_fuse(
                [[h.chunk.chunk_id for h in by_vector], [h.chunk.chunk_id for h in by_text]],
                k=self._rrf_k,
            )
            for cid, score in fused.items():
                merged[cid].rrf_score = score
            ordered = sorted(merged.values(), key=lambda h: (-h.rrf_score, h.chunk.chunk_id))

            best = max(
                (h.vector_score for h in ordered if h.vector_score is not None), default=None
            )
            relevant = [
                h
                for h in ordered
                if h.vector_score is not None and h.vector_score >= self._min_score
            ]
            if self._reranker is not None and relevant:
                allowed = {h.chunk.chunk_id for h in relevant}
                reranked = await self._reranker.rerank(query, relevant)
                # A reranker may reorder or drop, but can never introduce chunks.
                relevant = [h for h in reranked if h.chunk.chunk_id in allowed]
            final = relevant[: self._top_k]
            version = await self._repo.corpus_version(access.tenant_id)
            set_attribute(span, "rag.candidates", len(ordered))
            set_attribute(span, "rag.returned", len(final))
            set_attribute(span, "rag.best_score", best)
            set_attribute(span, "rag.corpus_version", version)
            return RetrievalResult(
                retrieval_id=uuid.uuid4().hex,
                chunks=final,
                below_threshold=not final,
                best_vector_score=best,
                corpus_version=version,
                candidates_considered=len(ordered),
            )
