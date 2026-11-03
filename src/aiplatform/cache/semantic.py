"""Semantic cache (layer 10): reuse an answer for a sufficiently similar question. OFF by default.

Safety rules, all enforced here:
 * an entry is only visible inside its scope (tenant, role set, model, prompt version, corpus
   version), so different access levels and prompt or corpus changes never share answers;
 * a hit also requires the same retrieved chunk ids, so the answer's citations still apply;
 * the caller only uses it for first-turn, memory-free, tool-free requests;
 * a configurable fraction of hits is returned flagged so the route can audit the similarity.
In-memory only: vector search in Redis needs a module that was not verified (see docs).
"""

from __future__ import annotations

import math
import random
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from aiplatform.cache.exact import CachedAnswer
from aiplatform.gateway.base import LLMClient


@dataclass(frozen=True)
class SemanticHit:
    answer: CachedAnswer
    similarity: float
    audit: bool  # sampled for an audit entry


@dataclass
class _Entry:
    vector: list[float]
    chunk_ids: tuple[str, ...]
    answer: CachedAnswer
    expires: float


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class SemanticCache:
    def __init__(
        self,
        llm: LLMClient,
        embedding_model: str,
        *,
        threshold: float = 0.92,
        ttl_s: int = 3600,
        max_per_scope: int = 200,
        max_scopes: int = 1000,
        audit_sample_rate: float = 0.05,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        if not 0.5 <= threshold <= 1.0:
            raise ValueError("threshold must be in [0.5, 1.0]")
        self._llm, self._model = llm, embedding_model
        self._threshold, self._ttl = threshold, ttl_s
        self._per_scope, self._max_scopes = max_per_scope, max_scopes
        self._sample = audit_sample_rate
        self._clock = clock
        self._rng = rng or random.Random()  # noqa: S311 - audit sampling only, not security
        self._scopes: OrderedDict[str, list[_Entry]] = OrderedDict()
        self.hits = 0
        self.misses = 0

    async def _embed(self, text: str) -> list[float]:
        resp = await self._llm.embed([text], model=self._model)
        return list(resp.vectors[0])

    async def lookup(
        self, scope: str, query: str, chunk_ids: Sequence[str]
    ) -> tuple[SemanticHit | None, list[float] | None]:
        """Returns (hit, query_vector). The vector is reused by `store` to avoid a second call."""
        try:
            vector = await self._embed(query)
        except Exception:  # an embedding outage is a miss, never an error
            self.misses += 1
            return None, None
        now = self._clock()
        entries = [e for e in self._scopes.get(scope, []) if e.expires > now]
        if scope in self._scopes:
            self._scopes[scope] = entries
        best: tuple[float, _Entry] | None = None
        for e in entries:
            if e.chunk_ids != tuple(chunk_ids):
                continue
            sim = cosine(vector, e.vector)
            if sim >= self._threshold and (best is None or sim > best[0]):
                best = (sim, e)
        if best is None:
            self.misses += 1
            return None, vector
        self.hits += 1
        return SemanticHit(
            best[1].answer, round(best[0], 4), self._rng.random() < self._sample
        ), vector

    def store(
        self, scope: str, vector: list[float], chunk_ids: Sequence[str], answer: CachedAnswer
    ) -> None:
        entries = self._scopes.setdefault(scope, [])
        entries.append(_Entry(vector, tuple(chunk_ids), answer, self._clock() + self._ttl))
        del entries[: max(0, len(entries) - self._per_scope)]
        self._scopes.move_to_end(scope)
        while len(self._scopes) > self._max_scopes:
            self._scopes.popitem(last=False)
