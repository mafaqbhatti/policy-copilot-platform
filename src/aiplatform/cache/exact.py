"""Exact-match response cache with explicit cacheability rules (layer 10)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from aiplatform.cache.base import CacheBackend
from aiplatform.observability.logging import get_logger

log = get_logger("cache")


class CachedAnswer(BaseModel):
    message: str
    provider: str
    model: str


@dataclass(frozen=True)
class Cacheability:
    ok: bool
    reason: str = ""


def cacheability(
    *, tools_offered: bool, memory_used: bool, has_history: bool = True, canned: bool = False
) -> Cacheability:
    """Requests that depend on a person, a side effect, or a fixed reply never use the cache."""
    if tools_offered:
        return Cacheability(False, "tools")  # an answer may depend on or cause a side effect
    if memory_used:
        return Cacheability(False, "memory")  # personal facts or summaries are in the prompt
    if canned:
        return Cacheability(False, "canned")
    return Cacheability(True)


class ExactCache:
    def __init__(self, backend: CacheBackend, ttl_s: int) -> None:
        self._backend = backend
        self._ttl = ttl_s
        self.hits = 0
        self.misses = 0

    async def lookup(self, key: str) -> CachedAnswer | None:
        raw = await self._backend.get(key)
        if raw is None:
            self.misses += 1
            return None
        try:
            answer = CachedAnswer.model_validate_json(raw)
        except ValueError:
            log.warning("discarding an unreadable cache entry")
            await self._backend.delete(key)
            self.misses += 1
            return None
        self.hits += 1
        return answer

    async def store(self, key: str, answer: CachedAnswer) -> None:
        await self._backend.set(key, answer.model_dump_json(), self._ttl)
