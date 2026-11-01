"""Request rate limiting: token buckets per user and per tenant.

The in-memory adapter is per process. With several API instances each enforces its own bucket,
so the effective limit is (instances x limit); a shared-store adapter is a documented gap
(see STATUS.md).
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    retry_after_s: float = 0.0


class RateLimiter(Protocol):
    def check(self, key: str) -> RateDecision: ...


class InMemoryRateLimiter:
    def __init__(
        self,
        per_minute: float,
        burst: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 100_000,
    ) -> None:
        if per_minute <= 0 or burst < 1:
            raise ValueError("per_minute must be > 0 and burst >= 1")
        self._rate = per_minute / 60.0
        self._burst = float(burst)
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, last_ts)
        self._lock = threading.Lock()

    def check(self, key: str) -> RateDecision:
        with self._lock:
            now = self._clock()
            tokens, last = self._buckets.get(key, (self._burst, now))
            tokens = min(self._burst, tokens + (now - last) * self._rate)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                self._evict(now)
                return RateDecision(True)
            self._buckets[key] = (tokens, now)
            return RateDecision(False, math.ceil((1.0 - tokens) / self._rate))

    def _evict(self, now: float) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        # Drop buckets that have fully refilled; they carry no state worth keeping.
        full_after = self._burst / self._rate
        for k in [k for k, (_, ts) in self._buckets.items() if now - ts >= full_after]:
            del self._buckets[k]
