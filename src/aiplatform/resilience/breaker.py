"""Circuit breaker per provider/model (layer 11): closed, open, half-open.

Counts consecutive health failures (timeouts, 429, 5xx). After `failure_threshold` it opens and
rejects calls for `open_s`; then it lets `half_open_max` probe calls through. A probe success
closes it; a probe failure re-opens it. Bad requests are not health failures.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

State = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    def __init__(
        self,
        failure_threshold: int = 5,
        open_s: float = 30.0,
        half_open_max: int = 1,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1 or half_open_max < 1 or open_s <= 0:
            raise ValueError("failure_threshold >= 1, half_open_max >= 1, open_s > 0")
        self._threshold, self._open_s, self._probes_max = failure_threshold, open_s, half_open_max
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._probes_in_flight = 0

    @property
    def state(self) -> State:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self._open_s:
            return "half_open"
        return "open"

    def retry_after_s(self) -> float:
        if self._opened_at is None:
            return 0.0
        return max(0.0, self._open_s - (self._clock() - self._opened_at))

    def allow(self) -> bool:
        """True when a call may proceed. In half-open this takes one of the probe slots."""
        state = self.state
        if state == "closed":
            return True
        if state == "open":
            return False
        if self._probes_in_flight < self._probes_max:
            self._probes_in_flight += 1
            return True
        return False

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._probes_in_flight = 0

    def record_failure(self) -> None:
        if self.state == "half_open":
            self._open()  # the probe failed: back to open for a full window
            return
        self._failures += 1
        if self._failures >= self._threshold:
            self._open()

    def release(self) -> None:
        """A call ended without a verdict (cancelled, or a non-health error)."""
        if self._probes_in_flight > 0:
            self._probes_in_flight -= 1

    def _open(self) -> None:
        self._opened_at = self._clock()
        self._probes_in_flight = 0


class BreakerRegistry:
    def __init__(
        self,
        failure_threshold: int = 5,
        open_s: float = 30.0,
        half_open_max: int = 1,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._args = (failure_threshold, open_s, half_open_max)
        self._clock = clock
        self._breakers: dict[str, CircuitBreaker] = {}

    def get(self, key: str) -> CircuitBreaker:
        if key not in self._breakers:
            self._breakers[key] = CircuitBreaker(*self._args, clock=self._clock)
        return self._breakers[key]

    def states(self) -> dict[str, State]:
        return {k: b.state for k, b in self._breakers.items()}
