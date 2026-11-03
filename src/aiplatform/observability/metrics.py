"""Prometheus metrics (layer 12).

One `Metrics` object per app with its own CollectorRegistry (no global state, so tests and
multiple apps never share counters). Labels are bounded on purpose: model, tool, stage, outcome and
route templates. There is no tenant, user or run label, because those grow without limit and would
break Prometheus; per-tenant usage lives in the usage API. p50/p95 are computed by Prometheus from
the histograms (`histogram_quantile`), see deploy/grafana/aiplatform.json.
"""

from __future__ import annotations

from typing import Any

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60)
TTFT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30)
WAIT_BUCKETS = (1, 5, 15, 60, 300, 900, 3600, 4 * 3600, 24 * 3600, 72 * 3600)

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry(auto_describe=True)
        r = self.registry
        self.http_seconds = Histogram(
            "aiplatform_http_request_duration_seconds",
            "HTTP request duration until the response body is finished.",
            ["route", "method", "status"],
            buckets=LATENCY_BUCKETS,
            registry=r,
        )
        self.llm_requests = Counter(
            "aiplatform_llm_requests_total",
            "Model generations by outcome (completed, error, cancelled, blocked).",
            ["model", "outcome"],
            registry=r,
        )
        self.llm_seconds = Histogram(
            "aiplatform_llm_latency_seconds",
            "Model generation latency.",
            ["model"],
            buckets=LATENCY_BUCKETS,
            registry=r,
        )
        self.ttft_seconds = Histogram(
            "aiplatform_llm_ttft_seconds",
            "Time to first token (streaming only).",
            ["model"],
            buckets=TTFT_BUCKETS,
            registry=r,
        )
        self.tokens = Counter(
            "aiplatform_llm_tokens_total",
            "Tokens by model and kind (prompt, completion).",
            ["model", "kind"],
            registry=r,
        )
        self.cost = Counter(
            "aiplatform_llm_cost_usd_total",
            "ESTIMATED cost from the configured price table, not a bill.",
            ["model"],
            registry=r,
        )
        self.cache = Counter(
            "aiplatform_cache_lookups_total",
            "Cache lookups by result (hit_exact, hit_semantic, miss).",
            ["result"],
            registry=r,
        )
        self.resilience = Counter(
            "aiplatform_llm_resilience_events_total",
            "Retries, failures, fallbacks, breaker skips, stream cuts, outages.",
            ["event", "model"],
            registry=r,
        )
        self.guardrails = Counter(
            "aiplatform_guardrail_decisions_total",
            "Guardrail decisions by stage and action (allow, redact, block, escalate).",
            ["stage", "action"],
            registry=r,
        )
        self.tool_calls = Counter(
            "aiplatform_tool_calls_total",
            "Tool calls by tool and outcome (ok, error).",
            ["tool", "outcome"],
            registry=r,
        )
        self.approval_wait = Histogram(
            "aiplatform_approval_wait_seconds",
            "Time from approval request to a human decision.",
            ["outcome"],
            buckets=WAIT_BUCKETS,
            registry=r,
        )

    # -- recording helpers (all cheap and exception-safe) -------------------------------------
    def http(self, route: str, method: str, status: int, seconds: float) -> None:
        self.http_seconds.labels(route, method, str(status)).observe(seconds)

    def generation(
        self,
        *,
        model: str,
        outcome: str,
        latency_s: float | None = None,
        ttft_s: float | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float | None = None,
    ) -> None:
        model = model or "none"
        self.llm_requests.labels(model, outcome).inc()
        if latency_s is not None:
            self.llm_seconds.labels(model).observe(latency_s)
        if ttft_s is not None:
            self.ttft_seconds.labels(model).observe(ttft_s)
        if prompt_tokens:
            self.tokens.labels(model, "prompt").inc(prompt_tokens)
        if completion_tokens:
            self.tokens.labels(model, "completion").inc(completion_tokens)
        if cost_usd:
            self.cost.labels(model).inc(cost_usd)

    def cache_lookup(self, result: str) -> None:
        self.cache.labels(result).inc()

    def tool_call(self, tool: str, ok: bool) -> None:
        self.tool_calls.labels(tool, "ok" if ok else "error").inc()

    def approval_waited(self, seconds: float, outcome: str) -> None:
        self.approval_wait.labels(outcome).observe(max(0.0, seconds))

    def on_resilience(self, event: str, fields: dict[str, Any]) -> None:
        self.resilience.labels(event, str(fields.get("model", "-"))).inc()

    def on_guardrail(self, stage: str, action: str) -> None:
        self.guardrails.labels(stage, action).inc()

    def render(self) -> bytes:
        return generate_latest(self.registry)
