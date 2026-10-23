from __future__ import annotations

import io
import json
import logging

import pytest

from aiplatform.observability.logging import configure_logging, get_logger
from aiplatform.observability.redaction import REDACTED, redact_text, redact_value
from aiplatform.observability.tracing import Observability


@pytest.mark.parametrize(
    "secret",
    [
        "Bearer abcdef1234567890token",
        "sk-abcdefghijklmnop1234",
        "AKIAABCDEFGHIJKLMNOP",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl",
        "alice@example.com",
        "123-45-6789",
        "password=hunter2hunter2",
    ],
)
def test_redact_text_removes_secrets(secret: str) -> None:
    out = redact_text(f"before {secret} after")
    assert REDACTED in out
    assert secret.split("=")[-1] not in out


def test_redact_value_masks_sensitive_keys_and_nested_values() -> None:
    value = {
        "authorization": "Bearer x",
        "nested": {"api_key": "k", "note": "mail bob@example.org"},
    }
    out = redact_value(value)
    assert out["authorization"] == REDACTED
    assert out["nested"]["api_key"] == REDACTED
    assert "bob@example.org" not in out["nested"]["note"]


def test_json_logs_are_structured_redacted_and_drop_unknown_fields() -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream)
    log = get_logger("test")
    log.info(
        "user bob@example.com sent Bearer abcdef1234567890xyz",
        extra={
            "event": "chat",
            "tenant_id": "acme",
            "raw_prompt": "TOP SECRET PROMPT",
            "token": "t0k3n",
        },
    )
    line = json.loads(stream.getvalue().strip())
    assert line["event"] == "chat" and line["tenant_id"] == "acme"
    assert "bob@example.com" not in line["message"] and "abcdef1234567890xyz" not in line["message"]
    assert "raw_prompt" not in line and "TOP SECRET" not in stream.getvalue()
    assert "t0k3n" not in stream.getvalue()
    logging.getLogger("aiplatform").handlers.clear()


def test_spans_carry_redacted_attributes() -> None:
    obs = Observability()
    with obs.span("layer.test", {"tenant_id": "acme", "authorization": "Bearer abcdefgh12345678"}):
        pass
    span = obs.finished_spans()[0]
    assert span.name == "layer.test"
    assert span.attributes["tenant_id"] == "acme"
    assert span.attributes["authorization"] == REDACTED
