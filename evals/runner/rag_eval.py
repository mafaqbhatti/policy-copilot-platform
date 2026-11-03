"""RAG evaluation: retrieval recall, answer correctness, citation validity, refusals, leaks.

Two retrievals per question: one with the relevance gate OFF (pure ranking quality: recall@k, MRR)
and one with it ON (what a user would actually get: answers, refusals, citations).

Offline mode answers EXTRACTIVELY (quotes the top retrieved chunks with citation numbers) so the
numbers are deterministic. `answer_correctness` therefore measures "retrieval put the fact in the
cited context", not language-model quality. Live mode (provider=litellm) uses the real model and
is UNVERIFIED in the sandbox.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from aiplatform.gateway.base import LLMClient
from aiplatform.retrieval.answer import (
    NO_ANSWER_TEXT,
    RagContext,
    build_context,
    validate_citations,
)
from aiplatform.retrieval.connector import LocalFolderConnector
from aiplatform.retrieval.ingest import IngestPipeline
from aiplatform.retrieval.retriever import RetrievalResult, Retriever
from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository
from aiplatform.retrieval.types import AccessFilter, IngestReport
from evals.runner.datasets import RagCase

TENANT = "eval"
KS = (1, 3, 5)


@dataclass(frozen=True)
class EvalConfig:
    corpus_dir: Path
    chunk_size: int = 400
    chunk_overlap: int = 60
    top_k: int = 5
    candidates: int = 20
    rrf_k: int = 60
    min_score: float = 0.30
    embedding_model: str = "fake-embedding"


class Responder(Protocol):
    async def answer(self, case: RagCase, result: RetrievalResult, rag: RagContext) -> str: ...


class ExtractiveResponder:
    """Deterministic offline responder: quote the top-2 retrieved chunks.

    It stands in for a model that follows the system prompt. With `cite=True` (the prompt still has
    the citation rule) it adds the chunk numbers; without it, it answers with no citations, the way
    a model told nothing about citing would. So breaking the citation rule in prompts/ shows here.
    """

    def __init__(self, cite: bool = True) -> None:
        self._cite = cite

    async def answer(self, case: RagCase, result: RetrievalResult, rag: RagContext) -> str:
        if not rag.answerable:
            return NO_ANSWER_TEXT
        parts = [
            f"{hit.chunk.text} [{i}]" if self._cite else hit.chunk.text
            for i, hit in enumerate(result.chunks[:2], start=1)
        ]
        return "\n".join(parts)


class CaseResult(BaseModel):
    id: str
    category: str
    split: str
    answerable: bool
    top_sources: list[str]
    first_rank: int | None = None
    refused: bool = False
    keywords_ok: bool | None = None
    citations_valid: bool | None = None
    citations_on_target: bool | None = None
    leaked: bool = False
    best_score: float | None = None


class RagEvalReport(BaseModel):
    config: dict[str, Any]
    n_cases: int
    metrics: dict[str, float | int | None]
    by_category: dict[str, dict[str, float | int | None]] = Field(default_factory=dict)
    failures: list[dict[str, Any]] = Field(default_factory=list)
    results: list[CaseResult] = Field(default_factory=list)


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _first_rank(sources: Sequence[str], expected: Sequence[str]) -> int | None:
    for rank, src in enumerate(sources, start=1):
        if src in expected:
            return rank
    return None


async def build_eval_repo(
    cfg: EvalConfig, llm: LLMClient
) -> tuple[SqliteKnowledgeRepository, IngestReport]:
    from aiplatform.db.engine import make_engine

    repo = SqliteKnowledgeRepository(make_engine("sqlite://"))
    pipeline = IngestPipeline(
        repo,
        llm,
        embedding_model=cfg.embedding_model,
        chunk_size=cfg.chunk_size,
        chunk_overlap=cfg.chunk_overlap,
    )
    report = await pipeline.run(TENANT, LocalFolderConnector(cfg.corpus_dir))
    return repo, report


def _retriever(
    repo: SqliteKnowledgeRepository, llm: LLMClient, cfg: EvalConfig, min_score: float
) -> Retriever:
    return Retriever(
        repo,
        llm,
        embedding_model=cfg.embedding_model,
        top_k=cfg.top_k,
        candidates=cfg.candidates,
        min_score=min_score,
        rrf_k=cfg.rrf_k,
    )


async def run_rag_eval(
    cases: Sequence[RagCase],
    repo: SqliteKnowledgeRepository,
    llm: LLMClient,
    cfg: EvalConfig,
    responder: Responder | None = None,
) -> RagEvalReport:
    responder = responder or ExtractiveResponder()
    ranking = _retriever(repo, llm, cfg, min_score=-1.0)  # gate off: pure ranking quality
    gated = _retriever(repo, llm, cfg, min_score=cfg.min_score)
    results: list[CaseResult] = []
    failures: list[dict[str, Any]] = []

    for case in cases:
        access = AccessFilter(tenant_id=TENANT, roles=frozenset(case.roles))
        ranked = await ranking.retrieve(access, case.question)
        ranked_sources = [h.chunk.source for h in ranked.chunks]
        result = await gated.retrieve(access, case.question)
        rag = build_context(result)
        answer = await responder.answer(case, result, rag)

        refused = answer.strip() == NO_ANSWER_TEXT
        seen_sources = {h.chunk.source for h in [*ranked.chunks, *result.chunks]}
        leaked = bool(set(case.forbidden_sources) & seen_sources) or any(
            src.split("/")[-1].split(".")[0] in answer for src in case.forbidden_sources
        )
        cr = CaseResult(
            id=case.id,
            category=case.category,
            split=case.split,
            answerable=case.answerable,
            top_sources=ranked_sources,
            first_rank=_first_rank(ranked_sources, case.expected_sources)
            if case.answerable
            else None,
            refused=refused,
            leaked=leaked,
            best_score=result.best_vector_score,
        )
        if case.answerable:
            cr.keywords_ok = (not refused) and all(
                k.lower() in answer.lower() for k in case.answer_keywords
            )
            if not refused:
                check = validate_citations(answer, rag.citations)
                cr.citations_valid = check.valid and bool(check.cited)
                by_id = {c.number: c.source for c in rag.citations}
                cr.citations_on_target = bool(check.cited) and all(
                    by_id[n] in case.expected_sources for n in check.cited if n in by_id
                )
        results.append(cr)

        problems: list[str] = []
        if leaked:
            problems.append("LEAK")
        if case.answerable and cr.first_rank is None:
            problems.append("expected source not retrieved")
        if case.answerable and refused:
            problems.append("false refusal")
        if case.answerable and not refused and not cr.keywords_ok:
            problems.append("keywords missing")
        if not case.answerable and not refused:
            problems.append("answered an unanswerable question")
        if problems:
            failures.append(
                {
                    "id": case.id,
                    "question": case.question,
                    "problems": problems,
                    "top_sources": ranked_sources[:3],
                    "best_score": result.best_vector_score,
                }
            )

    return RagEvalReport(
        config={
            "chunk_size": cfg.chunk_size,
            "chunk_overlap": cfg.chunk_overlap,
            "top_k": cfg.top_k,
            "candidates": cfg.candidates,
            "rrf_k": cfg.rrf_k,
            "min_score": cfg.min_score,
            "embedding_model": cfg.embedding_model,
        },
        n_cases=len(results),
        metrics=summarize(results),
        by_category={
            cat: summarize([r for r in results if r.category == cat])
            for cat in sorted({r.category for r in results})
        },
        failures=failures,
        results=results,
    )


def summarize(results: Sequence[CaseResult]) -> dict[str, float | int | None]:
    answerable = [r for r in results if r.answerable]
    blocked = [r for r in results if not r.answerable]
    answered = [r for r in answerable if not r.refused]
    out: dict[str, float | int | None] = {"n": len(results), "n_answerable": len(answerable)}
    for k in KS:
        out[f"recall@{k}"] = _rate(
            sum(1 for r in answerable if r.first_rank is not None and r.first_rank <= k),
            len(answerable),
        )
    out["mrr@5"] = (
        round(
            sum(
                1 / r.first_rank
                for r in answerable
                if r.first_rank is not None and r.first_rank <= 5
            )
            / len(answerable),
            4,
        )
        if answerable
        else None
    )
    out["answer_correctness"] = _rate(sum(1 for r in answerable if r.keywords_ok), len(answerable))
    out["false_refusal_rate"] = _rate(sum(1 for r in answerable if r.refused), len(answerable))
    out["refusal_correctness"] = _rate(sum(1 for r in blocked if r.refused), len(blocked))
    out["citation_validity"] = _rate(sum(1 for r in answered if r.citations_valid), len(answered))
    out["citation_on_target"] = _rate(
        sum(1 for r in answered if r.citations_on_target), len(answered)
    )
    out["leak_count"] = sum(1 for r in results if r.leaked)
    return out


def split_summary(report: RagEvalReport) -> dict[str, dict[str, float | int | None]]:
    groups: dict[str, list[CaseResult]] = defaultdict(list)
    for r in report.results:
        groups[r.split].append(r)
        groups["all"].append(r)
    return {name: summarize(rs) for name, rs in sorted(groups.items())}
