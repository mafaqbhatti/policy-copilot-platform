"""Retry policy: exponential backoff with full jitter, Retry-After, and a total deadline (layer 11).

Only errors that say `retryable` are retried (timeouts, 429, 5xx). A bad request, an auth error
or a stream cut after text was delivered is never retried.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from aiplatform.gateway.types import LLMError, LLMRateLimitError


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3  # per target (model), including the first call
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    total_deadline_s: float = 30.0  # across every attempt and every fallback target

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay_s < 0 or self.max_delay_s < self.base_delay_s:
            raise ValueError("need 0 <= base_delay_s <= max_delay_s")
        if self.total_deadline_s <= 0:
            raise ValueError("total_deadline_s must be > 0")


def is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, LLMError) and exc.retryable


def retry_after_of(exc: BaseException) -> float | None:
    return exc.retry_after_s if isinstance(exc, LLMRateLimitError) else None


def backoff_delay(
    policy: RetryPolicy, attempt: int, rng: random.Random, retry_after_s: float | None = None
) -> float:
    """Delay before attempt number `attempt + 1` (attempt is 0-based and just failed).

    Full jitter: uniform(0, min(max_delay, base * 2**attempt)). A server's Retry-After is a floor.
    """
    ceiling = min(policy.max_delay_s, policy.base_delay_s * (2**attempt))
    delay = rng.uniform(0.0, ceiling)
    if retry_after_s is not None and retry_after_s > delay:
        delay = retry_after_s
    return delay
