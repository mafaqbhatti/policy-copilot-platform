"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from aiplatform.agent.factory import AgentBundle, build_agent, build_audit
from aiplatform.agent.run_store import InMemoryRunStore, RunStore
from aiplatform.agent.stream import GenerationStream
from aiplatform.agent.turn import TurnRunner
from aiplatform.api.admin_routes import router as admin_router
from aiplatform.api.agent_routes import router as agent_router
from aiplatform.api.chat import router as chat_router
from aiplatform.api.context import Authenticator
from aiplatform.api.health import Lifecycle, LifecycleMiddleware
from aiplatform.api.health import router as health_router
from aiplatform.api.memory_routes import router as memory_router
from aiplatform.api.metrics_route import MetricsMiddleware
from aiplatform.api.metrics_route import router as metrics_router
from aiplatform.api.public_routes import router as public_router
from aiplatform.api.security_mw import (
    DemoPauseMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from aiplatform.api.stream_route import router as stream_router
from aiplatform.auth.factory import build_authenticator
from aiplatform.cache.factory import CacheBundle, build_cache
from aiplatform.config import Settings, get_settings
from aiplatform.db.engine import make_engine_from_settings
from aiplatform.gateway.base import LLMClient
from aiplatform.gateway.factory import build_resilient_client, load_price_table
from aiplatform.guardrails.base import AllowAllGuard, OutputGuard
from aiplatform.guardrails.policy import GuardrailPolicyProvider
from aiplatform.guardrails.service import GuardrailService
from aiplatform.limits.factory import build_limits
from aiplatform.limits.rate import InMemoryRateLimiter
from aiplatform.limits.service import LimitsService
from aiplatform.memory.factory import build_memory
from aiplatform.memory.service import MemoryService
from aiplatform.observability.generations import GenerationRecorder
from aiplatform.observability.logging import get_logger
from aiplatform.observability.request_metrics import RequestMetricsWriter
from aiplatform.observability.tracing import Observability
from aiplatform.observability.usage import UsageRecorder, build_usage_recorder
from aiplatform.policy.engine import PolicyEngine
from aiplatform.prompts.loader import PromptStore
from aiplatform.prompts.tenants import StaticTenantConfigProvider, TenantConfigProvider
from aiplatform.resilience import ResilienceStats
from aiplatform.retention import RetentionService
from aiplatform.retrieval.base import KnowledgeRepository
from aiplatform.retrieval.ingest import IngestPipeline, IngestService
from aiplatform.retrieval.retriever import Retriever
from aiplatform.router.rules import RuleRouter

log = get_logger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    settings: Settings | None = None,
    *,
    llm: LLMClient | None = None,
    authenticator: Authenticator | None = None,
    tenant_configs: TenantConfigProvider | None = None,
    obs: Observability | None = None,
    run_store: RunStore | None = None,
    usage: UsageRecorder | None = None,
    output_guard: OutputGuard | None = None,
    generations: GenerationRecorder | None = None,
    knowledge: KnowledgeRepository | None = None,
    memory: MemoryService | None = None,
    limits: LimitsService | None = None,
    policy: PolicyEngine | None = None,
    agent: AgentBundle | None = None,
    guardrails: GuardrailService | None = None,
    cache: CacheBundle | None = None,
    router: RuleRouter | None = None,
    retention: RetentionService | None = None,
) -> FastAPI:
    """Build the app. Bad configuration raises here, so the process fails fast at startup."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        bundle: AgentBundle | None = app.state.agent
        if bundle is not None:
            await bundle.registry.verify_backends()  # fail fast: manifests must match servers
        app.state.request_metrics.start()
        yield
        finished = await lifecycle.drain(settings.shutdown_grace_s)
        if not finished:
            log.warning("shutdown grace expired", extra={"inflight": lifecycle.inflight})
        if bundle is not None:
            await bundle.registry.aclose()
        if app.state.memory is not None:
            await app.state.memory.drain()
        if app.state.cache is not None:
            await app.state.cache.backend.aclose()
        await app.state.request_metrics.aclose()

    lifecycle = Lifecycle()
    app = FastAPI(title="Policy Copilot Platform", version="0.1.0", lifespan=lifespan)
    app.state.lifecycle = lifecycle
    app.add_middleware(LifecycleMiddleware, lifecycle=lifecycle)
    llm_client = build_resilient_client(settings, llm)
    observability = obs or Observability()
    runs = run_store or InMemoryRunStore()
    db_engine = make_engine_from_settings(settings)
    app.state.db_engine = db_engine
    request_metrics = RequestMetricsWriter(db_engine, maxsize=settings.request_metrics_queue_size)
    app.state.request_metrics = request_metrics
    app.state.public_limiter = InMemoryRateLimiter(
        settings.public_rate_limit_per_min, settings.public_rate_limit_burst
    )
    app.state.public_cache = {}
    usage_recorder = usage or build_usage_recorder(settings, engine=db_engine)
    if memory is None and settings.memory_enabled:
        memory = build_memory(settings, llm_client, engine=db_engine)
    app.state.memory = memory
    limits = limits or build_limits(settings, engine=db_engine)
    app.state.limits = limits

    policy = policy or PolicyEngine.from_file(settings.policy_path)
    app.state.policy = policy

    app.state.settings = settings
    app.state.llm = llm_client
    app.state.metrics = observability.metrics
    resilience_stats = getattr(llm_client, "stats", None)
    if isinstance(resilience_stats, ResilienceStats):
        resilience_stats.listeners.append(observability.metrics.on_resilience)
    app.state.resilience_stats = resilience_stats
    app.add_middleware(MetricsMiddleware, obs=observability)
    app.add_middleware(DemoPauseMiddleware, paused=settings.demo_paused)
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(SecurityHeadersMiddleware, env=settings.env)
    cors_origins = settings.parsed_cors_origins()
    if cors_origins:
        allowed_headers = ["Authorization", "Content-Type", "X-Request-Id"]
        if settings.env != "prod":
            allowed_headers.extend(["X-Tenant-Id", "X-User-Id", "X-Roles"])
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=allowed_headers,
            expose_headers=["X-Request-Id", "Retry-After"],
            max_age=600,
        )
    trusted_proxies = settings.parsed_trusted_proxies()
    if trusted_proxies:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=trusted_proxies)
    app.state.obs = observability
    app.state.run_store = runs
    app.state.usage = usage_recorder
    app.state.knowledge = knowledge
    app.state.retriever = (
        Retriever(
            knowledge,
            llm_client,
            embedding_model=settings.embedding_model,
            top_k=settings.retrieval_top_k,
            candidates=settings.retrieval_candidates,
            min_score=settings.retrieval_min_score,
            rrf_k=settings.rrf_k,
            obs=observability,
        )
        if knowledge is not None
        else None
    )
    app.state.prompt_store = PromptStore(settings.prompts_dir)
    app.state.tenant_configs = tenant_configs or StaticTenantConfigProvider()
    app.state.turn_runner = TurnRunner(
        GenerationStream(
            llm_client,
            output_guard or AllowAllGuard(),
            observability,
            mode=settings.stream_mode,
            holdback_chunks=settings.stream_holdback_chunks,
            retract_message=settings.retract_message,
            price_table=load_price_table(settings),
        ),
        runs,
        usage_recorder,
        observability,
        generations,
        sink=memory,
        limits=limits,
        request_metrics=request_metrics,
    )
    audit = agent.audit if agent is not None else build_audit(settings, engine=db_engine)
    if guardrails is None and settings.guardrails_enabled:
        guardrails = GuardrailService(
            GuardrailPolicyProvider.from_file(settings.guardrails_path), audit
        )
    app.state.guardrails = guardrails
    if guardrails is not None:
        guardrails.stats.listeners.append(observability.metrics.on_guardrail)
    app.state.cache = cache or build_cache(settings, llm_client)
    app.state.router = router or (
        RuleRouter(
            {t: settings.model_for_tier(t) for t in ("fast", "standard", "strong")},
            allow_cheaper=settings.router_cheaper_tiers,
            long_input_chars=settings.router_long_input_chars,
        )
        if settings.router_enabled
        else None
    )
    if agent is None and settings.agent_enabled:
        agent = build_agent(
            settings,
            llm_client,
            usage_recorder,
            policy,
            engine=db_engine,
            limits=limits,
            record_turn=memory.record if memory is not None else None,
            audit=audit,
            guardrails=guardrails,
            metrics=observability.metrics,
            obs=observability,
        )
    app.state.agent = agent
    app.state.audit = audit
    app.state.retention = retention or RetentionService(db_engine, memory, limits.quota)
    app.state.ingest = (
        IngestService(
            knowledge,
            IngestPipeline(
                knowledge,
                llm_client,
                embedding_model=settings.embedding_model,
                chunk_size=settings.chunk_size_chars,
                chunk_overlap=settings.chunk_overlap_chars,
                max_pdf_pages=settings.ingest_max_pdf_pages,
                obs=observability,
            ),
        )
        if knowledge is not None
        else None
    )
    if authenticator is None:
        authenticator = build_authenticator(settings)
    app.state.authenticator = authenticator

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.include_router(health_router)
    app.include_router(public_router)
    app.include_router(metrics_router)
    app.include_router(chat_router)
    app.include_router(stream_router)
    app.include_router(memory_router)
    app.include_router(agent_router)
    app.include_router(admin_router)
    return app
