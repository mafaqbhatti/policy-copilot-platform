"""Usage and cost accounting per tenant and user. Costs are ESTIMATES from a config table."""

from __future__ import annotations

from collections import defaultdict
from typing import Protocol

from pydantic import BaseModel


class UsageEntry(BaseModel):
    tenant_id: str
    user_id: str
    run_id: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cost_estimate_usd: float | None


class UsageTotals(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_estimate_usd: float = 0.0
    requests: int = 0


class UsageRecorder(Protocol):
    def record(self, entry: UsageEntry) -> None: ...

    def totals(self, tenant_id: str, user_id: str | None = None) -> UsageTotals: ...


class InMemoryUsageRecorder:
    """Dev adapter. Budget caps (Milestone 7) read `totals` through this interface."""

    def __init__(self) -> None:
        self._entries: dict[str, list[UsageEntry]] = defaultdict(list)

    def record(self, entry: UsageEntry) -> None:
        self._entries[entry.tenant_id].append(entry)

    def totals(self, tenant_id: str, user_id: str | None = None) -> UsageTotals:
        out = UsageTotals()
        for e in self._entries.get(tenant_id, []):
            if user_id is not None and e.user_id != user_id:
                continue
            out.prompt_tokens += e.prompt_tokens
            out.completion_tokens += e.completion_tokens
            out.cost_estimate_usd += e.cost_estimate_usd or 0.0
            out.requests += 1
        return out
