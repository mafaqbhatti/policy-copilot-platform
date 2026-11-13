"""Assemble the agent stack (tools, policy, audit, approvals, loop) from settings."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import httpx
from mcp import StdioServerParameters
from sqlalchemy.engine import Engine

from aiplatform.agent.approvals import (
    ApprovalService,
    LogNotifier,
    Notifier,
    WebhookNotifier,
)
from aiplatform.agent.executor import ToolExecutor
from aiplatform.agent.loop import AgentRunner, TurnRecorder
from aiplatform.agent.store import AgentStore
from aiplatform.config import Settings
from aiplatform.db.engine import make_engine_from_settings
from aiplatform.db.schema import metadata
from aiplatform.gateway.base import LLMClient
from aiplatform.guardrails.service import GuardrailService
from aiplatform.limits.service import LimitsService
from aiplatform.observability.metrics import Metrics
from aiplatform.observability.tracing import Observability
from aiplatform.observability.usage import UsageRecorder
from aiplatform.policy.audit import AuditLog
from aiplatform.policy.engine import PolicyEngine
from aiplatform.tickets.service import TicketService
from aiplatform.tickets.tools import LocalTicketBackend
from aiplatform.tools.manifest import load_manifests
from aiplatform.tools.mcp_backend import McpStdioBackend
from aiplatform.tools.registry import ToolRegistry
from aiplatform.tools.types import ToolBackend

ROOT = Path(__file__).resolve().parents[3]


@dataclass
class AgentBundle:
    runner: AgentRunner
    store: AgentStore
    approvals: ApprovalService
    audit: AuditLog
    registry: ToolRegistry
    policy: PolicyEngine


def build_audit(settings: Settings, engine: Engine | None = None) -> AuditLog:
    engine = engine or make_engine_from_settings(settings)
    if engine.dialect.name == "sqlite":
        metadata.create_all(engine)
    return AuditLog(engine)


def build_agent(
    settings: Settings,
    llm: LLMClient,
    usage: UsageRecorder,
    policy: PolicyEngine,
    *,
    engine: Engine | None = None,
    audit: AuditLog | None = None,
    registry: ToolRegistry | None = None,
    notifier: Notifier | None = None,
    limits: LimitsService | None = None,
    record_turn: TurnRecorder | None = None,
    guardrails: GuardrailService | None = None,
    metrics: Metrics | None = None,
    obs: Observability | None = None,
) -> AgentBundle:
    engine = engine or make_engine_from_settings(settings)
    if engine.dialect.name == "sqlite":
        metadata.create_all(engine)
    audit = audit or AuditLog(engine)
    if registry is None:
        registry = ToolRegistry(
            allowed_risks=("read", "write", "destructive"),
            read_retries=settings.tool_read_retries,
        )
        backend: ToolBackend
        tickets_url = settings.tickets_db_url or settings.db_url
        if settings.tools_backend == "mcp":
            backend = McpStdioBackend(
                StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "mcp_servers.tickets"],
                    cwd=str(ROOT),
                    env={"TICKETS_DB_URL": tickets_url, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT}"},
                )
            )
        else:
            backend = LocalTicketBackend(
                TicketService(
                    engine
                    if not settings.tickets_db_url
                    else make_engine_from_settings(settings, url=tickets_url)
                )
            )
        for manifest in load_manifests(settings.tools_manifest_path):
            registry.register(manifest, backend)
    if notifier is None:
        notifier = (
            WebhookNotifier(settings.approval_webhook_url, client=httpx.AsyncClient(timeout=5.0))
            if settings.approval_webhook_url
            else LogNotifier()
        )
    store = AgentStore(engine)
    approvals = ApprovalService(
        store,
        policy,
        audit,
        notifier,
        reminder_after_s=settings.approval_reminder_after_s,
        indeterminate_after_s=settings.approval_indeterminate_after_s,
        metrics=metrics,
    )
    executor = ToolExecutor(registry, policy, audit, approvals, store, guardrails, metrics, obs)
    runner = AgentRunner(
        llm,
        registry,
        policy,
        store,
        executor,
        approvals,
        usage,
        model=settings.model_for_tier("standard"),
        max_steps=settings.agent_max_steps,
        llm_timeout_s=settings.llm_timeout_s,
        max_output_tokens=settings.max_output_tokens,
        limits=limits,
        record_turn=record_turn,
        metrics=metrics,
        obs=obs,
        guardrails=guardrails,
    )
    return AgentBundle(runner, store, approvals, audit, registry, policy)
