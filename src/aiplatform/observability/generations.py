"""Generation records (prompt version, model, tokens, cost estimate, latency, TTFT).

Records never carry raw prompts or model output: only ids, hashes, counts and timings.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel


class GenerationRecord(BaseModel):
    run_id: str
    trace_id: str
    tenant_id: str
    user_id: str
    model: str
    provider: str
    state: str
    prompt_ids: str = ""
    prompt_versions: str = ""
    prompt_hash: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_estimate_usd: float | None = None  # always an ESTIMATE from the config price table
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    error_code: str | None = None


class GenerationRecorder(Protocol):
    def record(self, rec: GenerationRecord) -> None: ...

    def flush(self) -> None: ...


class NullGenerationRecorder:
    def record(self, rec: GenerationRecord) -> None:
        return None

    def flush(self) -> None:
        return None


class InMemoryGenerationRecorder:
    """Dev/test adapter."""

    def __init__(self) -> None:
        self.records: list[GenerationRecord] = []

    def record(self, rec: GenerationRecord) -> None:
        self.records.append(rec)

    def flush(self) -> None:
        return None
