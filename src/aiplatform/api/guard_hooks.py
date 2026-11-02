"""Route-side helpers for the guardrail layer (layer 09). All are no-ops when guardrails are off."""

from __future__ import annotations

from typing import Any

from aiplatform.api.context import RequestContext
from aiplatform.guardrails.base import OutputGuard
from aiplatform.guardrails.input import InputVerdict
from aiplatform.guardrails.output import OutputContext
from aiplatform.guardrails.service import OUTPUT_BLOCKED_TEXT, GuardrailService
from aiplatform.retrieval.answer import RagContext


def _service(state: Any) -> GuardrailService | None:
    svc: GuardrailService | None = getattr(state, "guardrails", None)
    return svc


async def gate_input(state: Any, ctx: RequestContext, text: str) -> InputVerdict:
    """Returns the verdict; callers use `verdict.text` (cleaned, redacted) from here on."""
    svc = _service(state)
    if svc is None:
        return InputVerdict(action="allow", text=text)
    return await svc.check_input(ctx, text)


def output_guard_for(
    state: Any, ctx: RequestContext, system_text: str, rag: RagContext | None
) -> OutputGuard | None:
    svc = _service(state)
    if svc is None:
        return None
    allowed = frozenset(c.number for c in rag.citations) if rag is not None else None
    sources = tuple(m.content for m in rag.context_messages) if rag is not None else ()
    return svc.output_suite(
        ctx.tenant_id,
        OutputContext(system_text=system_text, allowed_citations=allowed, sources_text=sources),
    )


async def guard_final_text(
    state: Any, ctx: RequestContext, guard: OutputGuard | None, text: str, run_id: str
) -> str:
    """Final check of a complete (non-streamed) answer."""
    svc = _service(state)
    if svc is None or guard is None:
        return text
    check = getattr(guard, "check_final", guard.check)
    verdict = check(text)
    if verdict.action == "allow":
        return text
    await svc.record_output(ctx, verdict, run_id)
    if verdict.action == "redact" and verdict.redacted_text is not None:
        return verdict.redacted_text
    return OUTPUT_BLOCKED_TEXT
