"""Dev adapter: SQLite with brute-force cosine search and in-process BM25."""

from __future__ import annotations

import math
from collections.abc import Sequence

from sqlalchemy.engine import Connection, Engine

from aiplatform.db.schema import metadata
from aiplatform.retrieval.bm25 import bm25_scores
from aiplatform.retrieval.sql_repo import SqlKnowledgeRepository, row_to_chunk
from aiplatform.retrieval.types import AccessFilter, ScoredChunk


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise ValueError(f"embedding dimension mismatch: {len(a)} vs {len(b)}")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class SqliteKnowledgeRepository(SqlKnowledgeRepository):
    name = "sqlite"

    def __init__(self, engine: Engine) -> None:
        if engine.dialect.name != "sqlite":
            raise ValueError("SqliteKnowledgeRepository needs a SQLite engine")
        super().__init__(engine)
        metadata.create_all(engine)

    async def search_vector(
        self, access: AccessFilter, query_embedding: Sequence[float], k: int
    ) -> list[ScoredChunk]:
        def work(conn: Connection) -> list[ScoredChunk]:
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

    async def search_text(
        self,
        access: AccessFilter,
        query: str,
        k: int,
        query_embedding: Sequence[float] | None = None,
    ) -> list[ScoredChunk]:
        def work(conn: Connection) -> list[ScoredChunk]:
            rows = conn.execute(self._visible_select(access)).all()
            scores = bm25_scores(query, [f"{r.heading} {r.text}" for r in rows])
            scored = [
                ScoredChunk(
                    chunk=row_to_chunk(r),
                    text_score=s,
                    vector_score=cosine(query_embedding, r.embedding) if query_embedding else None,
                )
                for r, s in zip(rows, scores, strict=True)
                if s > 0
            ]
            scored.sort(key=lambda s: (-(s.text_score or 0.0), s.chunk.chunk_id))
            return scored[:k]

        return await self._run(work)
