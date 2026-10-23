"""Run persistence interface (layer 04 now; agent_runs/run_steps state in Milestone 4).

Every method takes tenant_id: a run is never readable or writable across tenants.
The in-memory adapter is the dev adapter. SQL adapters arrive with the db layer (Milestone 2).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field

RunState = Literal["running", "completed", "error", "cancelled", "blocked"]


class RunRecord(BaseModel):
    run_id: str
    tenant_id: str
    user_id: str
    conversation_id: str
    state: RunState = "running"
    assistant_text: str = ""
    model: str = ""
    provider: str = ""
    prompt_hash: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_estimate_usd: float | None = None
    error_code: str | None = None
    complete: bool = False  # False when the text is partial (cancelled or interrupted)
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None


class RunStore(Protocol):
    async def create(self, record: RunRecord) -> None: ...

    async def finalize(
        self,
        tenant_id: str,
        run_id: str,
        *,
        state: RunState,
        assistant_text: str,
        complete: bool,
        model: str,
        provider: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_estimate_usd: float | None,
        error_code: str | None = None,
    ) -> None: ...

    async def get(self, tenant_id: str, run_id: str) -> RunRecord | None: ...


class InMemoryRunStore:
    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], RunRecord] = {}
        self._lock = asyncio.Lock()

    async def create(self, record: RunRecord) -> None:
        async with self._lock:
            self._runs[(record.tenant_id, record.run_id)] = record

    async def finalize(
        self,
        tenant_id: str,
        run_id: str,
        *,
        state: RunState,
        assistant_text: str,
        complete: bool,
        model: str,
        provider: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_estimate_usd: float | None,
        error_code: str | None = None,
    ) -> None:
        async with self._lock:
            record = self._runs.get((tenant_id, run_id))
            if record is None:
                raise KeyError(f"unknown run {run_id!r} for tenant")
            self._runs[(tenant_id, run_id)] = record.model_copy(
                update={
                    "state": state,
                    "assistant_text": assistant_text,
                    "complete": complete,
                    "model": model,
                    "provider": provider,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "cost_estimate_usd": cost_estimate_usd,
                    "error_code": error_code,
                    "finished_at": datetime.now(UTC),
                }
            )

    async def get(self, tenant_id: str, run_id: str) -> RunRecord | None:
        return self._runs.get((tenant_id, run_id))
