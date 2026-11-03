from __future__ import annotations

from dataclasses import dataclass

from aiplatform.cache.base import CacheBackend, InMemoryCache
from aiplatform.cache.exact import ExactCache
from aiplatform.cache.semantic import SemanticCache
from aiplatform.config import Settings
from aiplatform.gateway.base import LLMClient


@dataclass
class CacheBundle:
    backend: CacheBackend
    exact: ExactCache
    semantic: SemanticCache | None


def build_cache(settings: Settings, llm: LLMClient) -> CacheBundle | None:
    if not settings.cache_enabled:
        return None
    backend: CacheBackend
    if settings.cache_backend == "redis":
        from aiplatform.cache.redis_cache import RedisCache  # noqa: PLC0415

        backend = RedisCache.from_url(settings.redis_url)
    else:
        backend = InMemoryCache(settings.cache_max_entries)
    semantic = (
        SemanticCache(
            llm,
            settings.embedding_model,
            threshold=settings.semantic_cache_threshold,
            ttl_s=settings.cache_ttl_s,
            audit_sample_rate=settings.semantic_cache_audit_sample,
        )
        if settings.semantic_cache_enabled
        else None
    )
    return CacheBundle(backend, ExactCache(backend, settings.cache_ttl_s), semantic)
