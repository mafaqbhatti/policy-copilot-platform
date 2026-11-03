"""Counters and hooks for retries, failovers and breaker decisions (feeds metrics and logs)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

Listener = Callable[[str, dict[str, Any]], None]


class ResilienceStats:
    def __init__(self) -> None:
        self.counts: Counter[tuple[str, str]] = Counter()  # (event, model)
        self.listeners: list[Listener] = []

    def emit(self, event: str, model: str, **fields: Any) -> None:
        self.counts[(event, model)] += 1
        for listener in self.listeners:
            try:
                listener(event, {"model": model, **fields})
            except Exception:  # noqa: S110 - a broken listener must not break a request
                pass

    def total(self, event: str) -> int:
        return sum(n for (e, _), n in self.counts.items() if e == event)
