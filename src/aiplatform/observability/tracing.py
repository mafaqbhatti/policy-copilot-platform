"""OpenTelemetry tracing: one trace per request, one span per layer.

A TracerProvider is created per Observability instance (not global) so tests and multiple apps
never share state. The in-memory exporter is the dev/test adapter; production passes a real
SpanExporter (OTLP exporter package is not installed here: see OPEN_QUESTIONS.md).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span, Tracer

from aiplatform.observability.metrics import Metrics
from aiplatform.observability.redaction import redact_value


class Observability:
    def __init__(self, exporter: SpanExporter | None = None) -> None:
        self.exporter: SpanExporter = exporter or InMemorySpanExporter()
        self.metrics = Metrics()
        resource = Resource.create({"service.name": "policy-copilot-platform"})
        self.provider = TracerProvider(resource=resource)
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer: Tracer = self.provider.get_tracer("aiplatform")

    @contextmanager
    def span(self, name: str, attributes: Mapping[str, Any] | None = None) -> Iterator[Span]:
        with self.tracer.start_as_current_span(name) as span:
            for key, value in (attributes or {}).items():
                set_attribute(span, key, value)
            yield span

    def finished_spans(self) -> list[Any]:
        if isinstance(self.exporter, InMemorySpanExporter):
            return list(self.exporter.get_finished_spans())
        return []

    def shutdown(self) -> None:
        self.provider.shutdown()


def set_attribute(span: Span, key: str, value: Any) -> None:
    """Set a span attribute with redaction. Callers must not pass raw prompts or outputs."""
    if value is None:
        return
    safe = redact_value(value, key=key)
    if isinstance(safe, str | bool | int | float):
        span.set_attribute(key, safe)
    else:
        span.set_attribute(key, str(safe))
