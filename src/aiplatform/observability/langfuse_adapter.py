"""Langfuse generation recorder.

UNVERIFIED against a live Langfuse server (none is reachable from the sandbox). Verified against
the installed langfuse 5.3.0 only by reading signatures: `Langfuse(public_key, secret_key, host)`,
`start_observation(name, as_type="generation", model, usage_details, cost_details, metadata,
level, status_message)`, `.end()`, `.flush()`, `.shutdown()`. See docs/OPEN_QUESTIONS.md.

Langfuse is an optional extra (`pip install aiplatform[langfuse]`); it is imported lazily.
"""

from __future__ import annotations

import importlib
from typing import Any

from aiplatform.observability.generations import GenerationRecord
from aiplatform.observability.logging import get_logger

log = get_logger("langfuse")


class LangfuseGenerationRecorder:
    def __init__(
        self,
        client: Any | None = None,
        *,
        public_key: str | None = None,
        secret_key: str | None = None,
        host: str | None = None,
    ) -> None:
        if client is None:
            module = importlib.import_module("langfuse")
            client = module.Langfuse(public_key=public_key, secret_key=secret_key, host=host)
        self._client: Any = client

    def record(self, rec: GenerationRecord) -> None:
        """Best effort: observability must never break a chat turn."""
        try:
            # VERIFY: usage_details/cost_details key names ("input"/"output"/"total") against
            # a live Langfuse server; latency/TTFT go in metadata because start_observation has
            # no start_time parameter.
            usage = {
                "input": rec.prompt_tokens,
                "output": rec.completion_tokens,
                "total": rec.prompt_tokens + rec.completion_tokens,
            }
            kwargs: dict[str, Any] = {
                "name": "llm.generation",
                "as_type": "generation",
                "model": rec.model,
                "usage_details": usage,
                "metadata": {
                    "run_id": rec.run_id,
                    "trace_id": rec.trace_id,
                    "tenant_id": rec.tenant_id,
                    "provider": rec.provider,
                    "state": rec.state,
                    "prompt_ids": rec.prompt_ids,
                    "prompt_versions": rec.prompt_versions,
                    "prompt_hash": rec.prompt_hash,
                    "latency_ms": rec.latency_ms,
                    "ttft_ms": rec.ttft_ms,
                    "cost_is_estimate": True,
                },
            }
            if rec.cost_estimate_usd is not None:
                kwargs["cost_details"] = {"total": rec.cost_estimate_usd}
            if rec.state == "error":
                kwargs["level"] = "ERROR"
                kwargs["status_message"] = rec.error_code or "error"
            generation = self._client.start_observation(**kwargs)
            generation.end()
        except Exception:
            log.warning("langfuse record failed", extra={"event": "langfuse_failed"})

    def flush(self) -> None:
        try:
            self._client.flush()
        except Exception:
            log.warning("langfuse flush failed", extra={"event": "langfuse_failed"})
