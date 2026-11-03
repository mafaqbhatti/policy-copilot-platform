"""Cache backends behave the same: in-memory (dev) and Redis (prod, needs a server)."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator

import pytest

from aiplatform.cache.base import CacheBackend, InMemoryCache
from aiplatform.cache.redis_cache import RedisCache

REDIS_URL = os.environ.get("AIPLATFORM_TEST_REDIS_URL")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(params=["memory", "redis"])
async def backend(request: pytest.FixtureRequest) -> AsyncIterator[CacheBackend]:
    if request.param == "memory":
        yield InMemoryCache(max_entries=3)
        return
    if not REDIS_URL:
        pytest.skip("set AIPLATFORM_TEST_REDIS_URL to run the Redis adapter")
    cache = RedisCache.from_url(REDIS_URL, prefix=f"test:{uuid.uuid4().hex}:")
    yield cache
    await cache.aclose()


async def test_roundtrip_delete_and_miss(backend: CacheBackend) -> None:
    assert await backend.get("k") is None
    await backend.set("k", "v", 60)
    assert await backend.get("k") == "v"
    await backend.set("k", "v2", 60)
    assert await backend.get("k") == "v2"
    await backend.delete("k")
    assert await backend.get("k") is None
    await backend.delete("never-existed")  # no error


async def test_entries_expire(backend: CacheBackend) -> None:
    await backend.set("k", "v", 1)
    assert await backend.get("k") == "v"
    await asyncio.sleep(1.2)
    assert await backend.get("k") is None


async def test_non_positive_ttl_is_not_stored(backend: CacheBackend) -> None:
    await backend.set("k", "v", 0)
    assert await backend.get("k") is None


async def test_unicode_and_large_values(backend: CacheBackend) -> None:
    value = "naïve – 日本語 " * 5000
    await backend.set("u", value, 60)
    assert await backend.get("u") == value


async def test_memory_lru_eviction_and_ttl_with_a_fake_clock() -> None:
    clock = Clock()
    c = InMemoryCache(max_entries=2, clock=clock)
    await c.set("a", "1", 10)
    await c.set("b", "2", 10)
    assert await c.get("a") == "1"  # a is now most recent
    await c.set("c", "3", 10)  # evicts b
    assert await c.get("b") is None and await c.get("a") == "1" and await c.get("c") == "3"
    clock.now = 11
    assert await c.get("a") is None
    with pytest.raises(ValueError):
        InMemoryCache(max_entries=0)


async def test_redis_failures_degrade_to_misses_not_errors() -> None:
    dead = RedisCache.from_url("redis://127.0.0.1:1/0")  # nothing listens here
    assert await dead.get("k") is None
    await dead.set("k", "v", 10)
    await dead.delete("k")
    await dead.aclose()
