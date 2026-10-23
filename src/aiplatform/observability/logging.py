"""Structured JSON logging with redaction on by default."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

from aiplatform.observability.redaction import redact_text, redact_value

# Fields a caller may attach with `extra=`. Anything else is dropped, so raw prompts or
# model output cannot leak into logs by accident.
ALLOWED_FIELDS = frozenset(
    {
        "event",
        "trace_id",
        "tenant_id",
        "user_id",
        "run_id",
        "model",
        "provider",
        "status",
        "rule_id",
        "tool",
        "latency_ms",
        "prompt_tokens",
        "completion_tokens",
        "code",
        "chars",
        "seq",
    }
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        for key in ALLOWED_FIELDS:
            if hasattr(record, key):
                payload[key] = redact_value(getattr(record, key), key=key)
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(payload, default=str, sort_keys=True)


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> logging.Logger:
    logger = logging.getLogger("aiplatform")
    logger.setLevel(level)
    logger.handlers.clear()
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"aiplatform.{name}")
