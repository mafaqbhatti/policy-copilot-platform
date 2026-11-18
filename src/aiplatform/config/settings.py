"""Typed settings, validated at startup (fail fast on bad config)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_serializer, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Tier = Literal["fast", "standard", "strong"]


class ConfigError(ValueError):
    """Raised when configuration is invalid; the app must not start."""


def _is_placeholder(value: str) -> bool:
    return value.startswith("<") and value.endswith(">")


class Settings(BaseSettings):
    """Platform settings. Every value comes from env (AIPLATFORM_*) or a .env file."""

    model_config = SettingsConfigDict(
        env_prefix="AIPLATFORM_", env_file=".env", extra="ignore", frozen=True
    )

    env: Literal["dev", "test", "prod"] = "dev"
    db_url: str = Field(
        default="sqlite:///./data/aiplatform.sqlite3", repr=False
    )  # may hold a password
    db_pooler_mode: Literal["direct", "session", "transaction"] = "direct"
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=5, ge=0, le=100)
    db_pool_recycle_s: int = Field(default=1800, ge=30)
    db_connect_timeout_s: int = Field(default=10, ge=1, le=120)
    db_sslmode: Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] = (
        "prefer"
    )

    llm_provider: Literal["fake", "demo", "litellm"] = "fake"
    model_fast: str = "fake-fast"
    model_standard: str = "fake-standard"
    model_strong: str = "fake-strong"
    embedding_model: str = "fake-embedding"
    embedding_dim: int = Field(default=64, ge=2)  # vector size of embedding_model (Postgres column)
    price_table_path: Path | None = None
    llm_timeout_s: float = Field(default=30.0, gt=0)

    # Resilience (layer 11). Fallback lists are comma-separated model ids tried in order after the
    # tier's primary model. Empty means no fallback for that tier.
    resilience_enabled: bool = True
    retry_max_attempts: int = Field(default=3, ge=1, le=10)  # per model, including the first call
    retry_base_delay_s: float = Field(default=0.5, ge=0)
    retry_max_delay_s: float = Field(default=8.0, ge=0)
    retry_total_deadline_s: float = Field(default=45.0, gt=0)  # all attempts and fallbacks
    breaker_failure_threshold: int = Field(default=5, ge=1)
    breaker_open_s: float = Field(default=30.0, gt=0)
    breaker_half_open_max: int = Field(default=1, ge=1)
    model_fallbacks_fast: str = ""
    model_fallbacks_standard: str = ""
    model_fallbacks_strong: str = ""
    metrics_token: str = Field(
        default="", repr=False
    )  # bearer token for /metrics; required in prod or the route is hidden
    tool_read_retries: int = Field(default=1, ge=0, le=3)  # read tools only; never writes
    # What to do when document search is down: answer without documents (with a visible warning)
    # or refuse.
    retrieval_failure_mode: Literal["degrade", "refuse"] = "degrade"

    prompts_dir: Path = Path("prompts")
    default_prompt_id: str = "assistant.task"
    tenant_prompt_dir: Path | None = None

    max_input_chars: int = Field(default=8000, gt=0)
    max_output_tokens: int | None = Field(default=None, ge=16, le=8192)

    # Demo safety & public portfolio disclosure
    demo_mode: bool = False
    demo_paused: bool = False
    demo_tenant_id: str = "acme"
    demo_notice: str = (
        "Synthetic demo data only. Do not submit personal, confidential, "
        "or real company information."
    )
    request_metrics_queue_size: int = Field(default=256, ge=1, le=10_000)
    public_stats_cache_s: float = Field(default=60.0, ge=0.0, le=3600.0)
    public_rate_limit_per_min: float = Field(default=60.0, gt=0)
    public_rate_limit_burst: int = Field(default=20, ge=1)
    live_eval_reports_dir: Path = Path("evals/reports/live")
    offline_eval_baseline_path: Path = Path("evals/baselines/offline.json")

    # Ingestion (layer 03)
    chunk_size_chars: int = Field(default=800, ge=50)
    chunk_overlap_chars: int = Field(default=100, ge=0)
    ingest_max_file_bytes: int = Field(default=2_000_000, gt=0)
    ingest_max_pdf_pages: int = Field(default=300, gt=0)
    embed_batch_size: int = Field(default=32, ge=1)

    # Retrieval (layer 03). min_score is a cosine similarity and depends on the embedding model:
    # re-tune it with `make eval` whenever the embedding model changes.
    retrieval_top_k: int = Field(default=5, ge=1)
    retrieval_candidates: int = Field(default=20, ge=1)
    retrieval_min_score: float = Field(default=0.25, ge=-1.0, le=1.0)
    rrf_k: int = Field(default=60, ge=1)

    # Streaming (layer 04)
    stream_mode: Literal["buffered", "sliding_window"] = "sliding_window"
    stream_holdback_chunks: int = Field(default=8, ge=1)
    sse_heartbeat_s: float = Field(default=15.0, gt=0)
    sse_queue_size: int = Field(default=64, ge=1)
    client_write_timeout_s: float = Field(default=30.0, gt=0)
    retract_message: str = "This response was withdrawn because it violated a content policy."

    # CORS & HTTP hardening
    cors_origins: str = ""  # comma-separated explicit origins (no wildcard '*' in prod)
    trusted_proxy_hosts: str = "127.0.0.1"  # comma-separated proxy IPs/CIDRs for X-Forwarded-*
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024)

    # Authentication (layer 07). dev_header is for local development only (refused when env=prod).
    auth_mode: Literal["dev_header", "oidc"] = "dev_header"
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    oidc_algorithms: tuple[str, ...] = ("RS256", "ES256")
    oidc_tenant_claim: str = "tenant_id"
    oidc_roles_claim: str = "roles"
    oidc_probe_claim: str = "is_probe"
    oidc_role_map: dict[str, str] | None = None  # external role -> platform role; None = as is
    oidc_leeway_s: int = Field(default=30, ge=0, le=300)
    oidc_max_token_lifetime_s: int = Field(default=86400, ge=60)
    oidc_jwks_ttl_s: float = Field(default=600, gt=0)
    oidc_jwks_min_refresh_s: float = Field(default=30, ge=0)
    oidc_jwks_max_stale_s: float = Field(default=3600, gt=0)

    # Rate limits and quotas (layer 07). Rate limits are per process (see STATUS.md).
    rate_limit_per_min: float = Field(default=60, gt=0)
    rate_limit_burst: int = Field(default=20, ge=1)
    tenant_rate_limit_per_min: float = Field(default=600, gt=0)
    tenant_rate_limit_burst: int = Field(default=100, ge=1)
    daily_token_quota: int = Field(default=200_000, ge=0)  # per user per UTC day; 0 disables
    # Cap for a whole tenant per UTC day (denial of wallet); 0 disables. May overshoot by one call.
    tenant_daily_token_budget: int = Field(default=2_000_000, ge=0)
    # Persistence for quotas and usage totals: "auto" uses SQL in prod or on Postgres, memory in dev
    quota_store: Literal["auto", "memory", "sql"] = "auto"
    usage_store: Literal["auto", "memory", "sql"] = "auto"
    policy_path: Path = Path("config/policy.yaml")
    # Admin ingestion reads only below this folder; a request names a sub-folder of it.
    ingest_root: Path = Path("evals/corpus")
    shutdown_grace_s: float = Field(default=15.0, ge=0)  # wait for in-flight requests on SIGTERM
    ready_check_timeout_s: float = Field(default=2.0, gt=0)
    retention_days: int = Field(default=0, ge=0)  # 0: no scheduled purge; admin can still purge

    # Agent loop, tools and approvals (layers 06 and 08).
    agent_enabled: bool = True
    agent_max_steps: int = Field(default=6, ge=1, le=20)
    tools_backend: Literal["local", "mcp"] = "local"
    tools_manifest_path: Path = Path("config/tools/tickets.yaml")
    cache_enabled: bool = False
    cache_backend: Literal["memory", "redis"] = "memory"
    cache_ttl_s: int = Field(default=3600, gt=0)
    cache_max_entries: int = Field(default=1000, ge=1)
    redis_url: str = Field(default="redis://localhost:6379/0", repr=False)  # may hold a password
    semantic_cache_enabled: bool = False
    semantic_cache_threshold: float = Field(default=0.92, ge=0.5, le=1.0)
    semantic_cache_audit_sample: float = Field(default=0.05, ge=0, le=1)
    router_enabled: bool = True
    router_cheaper_tiers: bool = False
    router_long_input_chars: int = Field(default=3000, gt=0)
    guardrails_enabled: bool = True
    guardrails_path: Path = Path("config/guardrails.yaml")
    tickets_db_url: str = Field(default="", repr=False)  # empty: same database as db_url
    approval_webhook_url: str = ""
    approval_reminder_after_s: float = Field(default=900, gt=0)
    approval_indeterminate_after_s: float = Field(default=300, gt=0)

    # Memory (layer 05). Token counts are estimates (chars / chars_per_token), not billing numbers.
    memory_enabled: bool = True
    chars_per_token: float = Field(default=4.0, gt=0)
    memory_history_budget_tokens: int = Field(default=3000, ge=0)
    memory_summarize: bool = True
    memory_summary_max_tokens: int = Field(default=300, ge=50)
    memory_max_facts_in_prompt: int = Field(default=8, ge=0)
    memory_extract_facts: bool = False  # opt-in: automatically storing facts about people
    memory_max_facts_per_turn: int = Field(default=3, ge=1)
    memory_fact_retention_days: int | None = Field(default=365, ge=1)
    conversation_retention_days: int = Field(default=90, ge=1)

    def parsed_cors_origins(self) -> list[str]:
        """Explicit list of allowed CORS origins parsed from comma-separated `cors_origins`."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def parsed_trusted_proxies(self) -> list[str]:
        """List of trusted reverse-proxy hosts/CIDRs for forwarded headers."""
        return [h.strip() for h in self.trusted_proxy_hosts.split(",") if h.strip()]

    def use_sql_quota(self) -> bool:
        if self.quota_store == "sql":
            return True
        if self.quota_store == "memory":
            return False
        return self.env == "prod" or self.db_url.startswith("postgresql")

    def use_sql_usage(self) -> bool:
        if self.usage_store == "sql":
            return True
        if self.usage_store == "memory":
            return False
        return self.env == "prod" or self.db_url.startswith("postgresql")

    def model_for_tier(self, tier: Tier) -> str:
        return {
            "fast": self.model_fast,
            "standard": self.model_standard,
            "strong": self.model_strong,
        }[tier]

    def fallback_chains(self) -> dict[str, list[str]]:
        """Primary model -> ordered fallback models, built from the per-tier settings."""
        out: dict[str, list[str]] = {}
        for tier in ("fast", "standard", "strong"):
            raw: str = getattr(self, f"model_fallbacks_{tier}")
            extra = [m.strip() for m in raw.split(",") if m.strip()]
            primary = self.model_for_tier(tier)
            merged = out.setdefault(primary, [])
            merged.extend(m for m in extra if m != primary and m not in merged)
        return out

    @field_serializer("db_url", "redis_url", "tickets_db_url", "metrics_token")
    def _mask_secrets(self, value: str) -> str:
        """Dumps (logs, debug endpoints) never carry credentials; code reads the attribute."""
        return "***" if value else ""

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        if self.llm_provider == "litellm":
            for name in ("model_fast", "model_standard", "model_strong", "embedding_model"):
                value: str = getattr(self, name)
                if not value or _is_placeholder(value):
                    raise ConfigError(
                        f"{name} must be set to a real model id when llm_provider="
                        f"{self.llm_provider!r} (got {value!r})"
                    )
        if not 0 <= self.chunk_overlap_chars < self.chunk_size_chars // 2:
            raise ConfigError(
                "chunk_overlap_chars must be >= 0 and less than half chunk_size_chars"
            )
        if self.retrieval_candidates < self.retrieval_top_k:
            raise ConfigError("retrieval_candidates must be >= retrieval_top_k")
        if self.auth_mode == "oidc":
            for name in ("oidc_issuer", "oidc_audience", "oidc_jwks_url"):
                if not getattr(self, name):
                    raise ConfigError(f"{name} is required when auth_mode='oidc'")
            if self.env == "prod" and not self.oidc_jwks_url.startswith("https://"):
                raise ConfigError("oidc_jwks_url must use https when env='prod'")
        if self.env == "prod" and self.auth_mode == "dev_header":
            raise ConfigError("auth_mode='dev_header' is not allowed when env='prod'")
        if self.retry_max_delay_s < self.retry_base_delay_s:
            raise ConfigError("retry_max_delay_s must be >= retry_base_delay_s")
        if self.env == "prod" and self.llm_provider != "litellm":
            raise ConfigError(f"llm_provider={self.llm_provider!r} is not allowed when env='prod'")
        if self.env == "prod" and self.quota_store == "memory":
            raise ConfigError("quota_store='memory' is not allowed when env='prod'")
        if self.env == "prod" and self.usage_store == "memory":
            raise ConfigError("usage_store='memory' is not allowed when env='prod'")
        if (
            self.env == "prod"
            and self.db_url.startswith("postgresql")
            and self.db_sslmode in {"disable", "allow", "prefer"}
        ):
            raise ConfigError(
                "db_sslmode must be 'require', 'verify-ca', or 'verify-full' "
                "for PostgreSQL when env='prod'"
            )
        for origin in self.parsed_cors_origins():
            if origin == "*":
                if self.env == "prod":
                    raise ConfigError("cors_origins wildcard '*' is not allowed when env='prod'")
                continue
            parts = urlsplit(origin)
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                raise ConfigError(f"invalid CORS origin {origin!r}: expected http(s)://host[:port]")
            if parts.path not in {"", "/"} or origin.endswith("/") or parts.query or parts.fragment:
                raise ConfigError(
                    f"invalid CORS origin {origin!r}: no path, trailing slash, or query allowed"
                )
            if self.env == "prod" and parts.scheme != "https":
                raise ConfigError(f"cors_origins entry {origin!r} must use https when env='prod'")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
