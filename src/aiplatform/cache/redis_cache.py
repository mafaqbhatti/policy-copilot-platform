"""Redis adapter (prod). Failures degrade to a miss: a broken cache must not break answers."""

from __future__ import annotations

from typing import Any

from aiplatform.observability.logging import get_logger

log = get_logger("cache.redis")


class RedisCache:
    def __init__(self, client: Any, prefix: str = "aip:cache:") -> None:
        self._r = client
        self._prefix = prefix

    @classmethod
    def from_url(cls, url: str, prefix: str = "aip:cache:") -> RedisCache:
        import redis.asyncio as aioredis  # noqa: PLC0415

        return cls(aioredis.from_url(url, decode_responses=True, socket_timeout=0.5), prefix)

    async def get(self, key: str) -> str | None:
        try:
            value = await self._r.get(self._prefix + key)
        except Exception:
            log.warning("redis cache get failed; treating as a miss")
            return None
        return value if isinstance(value, str) else None

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        if ttl_s <= 0:
            return
        try:
            await self._r.set(self._prefix + key, value, ex=ttl_s)
        except Exception:
            log.warning("redis cache set failed; entry not stored")

    async def delete(self, key: str) -> None:
        try:
            await self._r.delete(self._prefix + key)
        except Exception:
            log.warning("redis cache delete failed")

    async def aclose(self) -> None:
        try:
            await self._r.aclose()
        except Exception:
            log.warning("redis cache close failed")
