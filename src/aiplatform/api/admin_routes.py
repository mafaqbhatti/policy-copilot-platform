"""Tenant administration: ingestion, audit read/export, usage, user-data deletion, retention.

Every route needs a `tenant-admin` role through the policy engine and acts only on the caller's own
tenant (taken from the token, never from the body or path). Admin actions are written to the audit
log, including refusals made by the policy engine.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from aiplatform.api.authz import authorize
from aiplatform.api.context import RequestContext, current_context
from aiplatform.db.demo_data import reset_demo_state
from aiplatform.memory.facts import MAX_FACT_CHARS
from aiplatform.policy.audit import AuditEntry, AuditLog
from aiplatform.retrieval.connector import ConnectorError, LocalFolderConnector

router = APIRouter(prefix="/v1/admin")
Ctx = Annotated[RequestContext, Depends(current_context)]

EXPORT_PAGE = 500
EXPORT_MAX_ROWS = 50_000


class IngestIn(BaseModel):
    path: str = Field(default="", max_length=200, description="sub-folder of the ingest root")


class PurgeIn(BaseModel):
    days: int = Field(ge=1, le=3650)


class TenantFactIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_FACT_CHARS)


def resolve_ingest_path(root: Path, requested: str) -> Path:
    """The folder to ingest, guaranteed to be inside `root` (no `..`, absolute path or symlink)."""
    base = root.resolve()
    candidate = (base / requested).resolve() if requested else base
    if not candidate.is_relative_to(base) or Path(requested).is_absolute():
        raise HTTPException(status_code=400, detail="path must stay inside the ingest root")
    if not candidate.is_dir():
        raise HTTPException(status_code=400, detail="path is not a folder under the ingest root")
    return candidate


async def _audit(
    request: Request, ctx: RequestContext, action: str, resource: str, **detail: Any
) -> None:
    audit: AuditLog | None = getattr(request.app.state, "audit", None)
    if audit is not None:
        await audit.append(
            tenant_id=ctx.tenant_id,
            actor_id=ctx.user_id,
            actor_roles=ctx.roles,
            action=action,
            resource=resource,
            decision="allow",
            trace_id=ctx.trace_id or "",
            detail=detail,
        )


def _need(request: Request, name: str) -> Any:
    value = getattr(request.app.state, name, None)
    if value is None:
        raise HTTPException(status_code=501, detail=f"{name} is not enabled on this deployment")
    return value


@router.post("/ingest", status_code=202)
async def start_ingest(body: IngestIn, request: Request, ctx: Ctx) -> dict[str, Any]:
    await authorize(request.app.state, ctx, "admin.ingest")
    service = _need(request, "ingest")
    folder = resolve_ingest_path(request.app.state.settings.ingest_root, body.path)
    settings = request.app.state.settings
    try:
        connector = LocalFolderConnector(folder, max_file_bytes=settings.ingest_max_file_bytes)
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail="folder cannot be read") from exc
    job = await service.start(ctx.tenant_id, connector)
    await _audit(request, ctx, "admin.ingest", body.path or ".", job_id=job.job_id)
    return {"job_id": job.job_id, "status": job.status}


@router.get("/ingest/{job_id}")
async def ingest_status(job_id: str, request: Request, ctx: Ctx) -> dict[str, Any]:
    await authorize(request.app.state, ctx, "admin.ingest")
    knowledge = _need(request, "knowledge")
    job = await knowledge.get_job(ctx.tenant_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return {
        "job_id": job.job_id,
        "status": job.status,
        "created": job.report.created,
        "updated": job.report.updated,
        "unchanged": job.report.unchanged,
        "deleted": job.report.deleted,
        "quarantined": len(job.report.quarantined),
        "errors": len(job.report.errors),
    }


def _entry_json(e: AuditEntry) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(e.model_dump_json())
    return out


@router.get("/audit")
async def audit_list(
    request: Request,
    ctx: Ctx,
    limit: Annotated[int, Query(ge=1, le=EXPORT_PAGE)] = 100,
    action: str | None = None,
    run_id: str | None = None,
) -> list[dict[str, Any]]:
    await authorize(request.app.state, ctx, "audit.read")
    audit: AuditLog = _need(request, "audit")
    rows = await audit.list(ctx.tenant_id, limit=limit, action=action, run_id=run_id)
    return [_entry_json(r) for r in rows]


@router.get("/audit/export")
async def audit_export(
    request: Request,
    ctx: Ctx,
    max_rows: Annotated[int, Query(ge=1, le=EXPORT_MAX_ROWS)] = 5000,
) -> StreamingResponse:
    """Newest first, one JSON object per line (NDJSON), this tenant only."""
    await authorize(request.app.state, ctx, "admin.audit.export")
    audit: AuditLog = _need(request, "audit")
    await _audit(request, ctx, "admin.audit.export", "audit_log", max_rows=max_rows)

    async def lines() -> AsyncIterator[bytes]:
        sent = 0
        cursor: tuple[datetime, str] | None = None
        while sent < max_rows:
            want = min(EXPORT_PAGE, max_rows - sent)
            page = await audit.list(ctx.tenant_id, limit=want, cursor=cursor)
            for entry in page:
                yield (json.dumps(_entry_json(entry), separators=(",", ":")) + "\n").encode()
            sent += len(page)
            if len(page) < want:
                return
            cursor = (page[-1].ts, page[-1].audit_id)

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": "attachment; filename=audit.ndjson"},
    )


@router.get("/usage")
async def usage_today(request: Request, ctx: Ctx) -> dict[str, Any]:
    await authorize(request.app.state, ctx, "admin.usage.read")
    limits = _need(request, "limits")
    settings = request.app.state.settings
    return {
        "tenant_tokens_today": await limits.quota.tenant_used(ctx.tenant_id),
        "tenant_daily_token_budget": settings.tenant_daily_token_budget,
        "user_daily_token_quota": settings.daily_token_quota,
    }


@router.delete("/users/{user_id}/data")
async def delete_user_data(user_id: str, request: Request, ctx: Ctx) -> dict[str, Any]:
    await authorize(request.app.state, ctx, "admin.user.delete")
    retention = _need(request, "retention")
    counts = await retention.delete_user_data(ctx.tenant_id, user_id)
    await _audit(request, ctx, "admin.user.delete", user_id, **counts)
    return {"user_id": user_id, "deleted": counts}


@router.post("/retention/purge")
async def retention_purge(body: PurgeIn, request: Request, ctx: Ctx) -> dict[str, Any]:
    await authorize(request.app.state, ctx, "admin.retention.purge")
    retention = _need(request, "retention")
    counts = await retention.purge(ctx.tenant_id, body.days)
    await _audit(request, ctx, "admin.retention.purge", f"{body.days}d", **counts)
    return {"days": body.days, "deleted": counts}


@router.post("/memory/tenant-facts", status_code=201)
async def add_tenant_fact(body: TenantFactIn, request: Request, ctx: Ctx) -> dict[str, Any]:
    """Tenant-wide memory facts (for example "the company fiscal year starts in April")."""
    await authorize(request.app.state, ctx, "admin.memory.write")
    memory = _need(request, "memory")
    guard_error = memory.guard.check(body.text)
    if guard_error:
        raise HTTPException(status_code=422, detail="fact rejected by the memory guard")
    fact = await memory.facts.add(
        ctx.tenant_id,
        ctx.user_id,
        body.text,
        source="admin",
        scope="tenant",
        allow_tenant_scope=True,
    )
    await _audit(request, ctx, "admin.memory.write", "tenant-fact", stored=fact is not None)
    return {"stored": fact is not None, "fact_id": fact.fact_id if fact else None}


@router.post("/demo/reset")
async def reset_demo(request: Request, ctx: Ctx) -> dict[str, Any]:
    """Reset tickets, runs, and approvals back to baseline for the configured demo tenant only."""
    await authorize(request.app.state, ctx, "admin.demo.reset")
    demo_tenant: str = request.app.state.settings.demo_tenant_id
    if ctx.tenant_id != demo_tenant:
        audit: AuditLog | None = getattr(request.app.state, "audit", None)
        if audit is not None:
            await audit.append(
                tenant_id=ctx.tenant_id,
                actor_id=ctx.user_id,
                actor_roles=ctx.roles,
                action="admin.demo.reset",
                resource=ctx.tenant_id,
                decision="deny",
                rule_id="demo_tenant_only",
                trace_id=ctx.trace_id or "",
                detail={"reason": "not_demo_tenant"},
            )
        raise HTTPException(
            status_code=403,
            detail="demo reset is restricted to the configured demo tenant",
        )
    counts = await reset_demo_state(request.app.state.db_engine, ctx.tenant_id)
    await _audit(request, ctx, "admin.demo.reset", ctx.tenant_id, **counts)
    return {"tenant_id": ctx.tenant_id, "reset": counts}
