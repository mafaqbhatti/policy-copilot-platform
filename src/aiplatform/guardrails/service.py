"""Guardrail service: one entry point for routes and the tool executor (layer 09).

Resolves the tenant's policy, runs the guards, counts decisions and writes an audit entry for
every decision that is not a plain allow. Audit entries hold rule ids and entity counts, never
the text that triggered them. A failing audit write never turns a block into an allow.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from aiplatform.api.context import RequestContext
from aiplatform.guardrails.base import ALLOW, Verdict
from aiplatform.guardrails.injection import RuleInjectionDetector
from aiplatform.guardrails.input import InputGuard, InputVerdict
from aiplatform.guardrails.output import OutputContext, OutputGuardSuite
from aiplatform.guardrails.pii import PiiDetector, RegexPiiDetector
from aiplatform.guardrails.policy import GuardrailPolicy, GuardrailPolicyProvider
from aiplatform.guardrails.tool_args import ToolArgGuard
from aiplatform.observability.logging import get_logger
from aiplatform.policy.audit import AuditLog

log = get_logger("guardrails")

OUTPUT_BLOCKED_TEXT = (
    "I can't share that response. Please rephrase your question or contact IT support."
)


class GuardrailStats:
    """In-process decision counters (stage, action, rule). Exported as metrics in Milestone 6."""

    def __init__(self) -> None:
        self.counts: Counter[tuple[str, str, str]] = Counter()
        self.listeners: list[Callable[[str, str], None]] = []  # e.g. Prometheus

    def add(self, stage: str, action: str, rule_id: str = "") -> None:
        self.counts[(stage, action, rule_id)] += 1
        for listener in self.listeners:
            try:
                listener(stage, action)
            except Exception:  # noqa: S110 - metrics must never change a safety decision
                pass

    def blocks(self) -> int:
        return sum(
            n for (_, action, _), n in self.counts.items() if action in {"block", "escalate"}
        )


class GuardrailService:
    def __init__(
        self,
        policies: GuardrailPolicyProvider,
        audit: AuditLog | None = None,
        *,
        detector: PiiDetector | None = None,
        injection: RuleInjectionDetector | None = None,
    ) -> None:
        self._policies = policies
        self._audit = audit
        self._detector = detector or RegexPiiDetector()
        self._injection = injection or RuleInjectionDetector()
        self._input = InputGuard(self._detector, self._injection)
        self.stats = GuardrailStats()

    def policy(self, tenant_id: str) -> GuardrailPolicy:
        return self._policies.get(tenant_id)

    async def _record(
        self, ctx: RequestContext, action: str, stage: str, decision: str, rules: list[str],
        run_id: str = "", detail: dict[str, Any] | None = None,
    ) -> None:  # fmt: skip
        self.stats.add(stage, decision, rules[0] if rules else "")
        if decision == "allow" or self._audit is None:
            return
        try:
            await self._audit.append(
                tenant_id=ctx.tenant_id, actor_id=ctx.user_id, actor_roles=ctx.roles,
                action=action, resource=stage, decision=decision, rule_id=rules[0] if rules else "",
                run_id=run_id, trace_id=ctx.trace_id,
                detail={"rules": ",".join(rules), **(detail or {})},
            )  # fmt: skip
        except Exception:
            log.exception("audit write failed for a guardrail decision")

    async def check_input(self, ctx: RequestContext, text: str) -> InputVerdict:
        verdict = self._input.check(text, self._policies.get(ctx.tenant_id))
        await self._record(
            ctx, "guardrail.input", "input", verdict.action, verdict.rule_ids,
            detail={
                "score": verdict.injection_score,
                **{f"n_{k}": v for k, v in verdict.entities.items()},
            },
        )  # fmt: skip
        return verdict

    def output_suite(
        self, tenant_id: str, context: OutputContext | None = None
    ) -> OutputGuardSuite:
        return OutputGuardSuite(self._policies.get(tenant_id), context, self._detector)

    async def record_output(self, ctx: RequestContext, verdict: Verdict, run_id: str = "") -> None:
        rules = [verdict.rule_id] if verdict.rule_id else []
        await self._record(ctx, "guardrail.output", "output", verdict.action, rules, run_id)

    def tool_arg_guard(self, tenant_id: str) -> ToolArgGuard:
        return ToolArgGuard(self._policies.get(tenant_id).tool_args, self._detector)

    async def check_tool_args(
        self, ctx: RequestContext, tool: str, arguments: dict[str, object], run_id: str = ""
    ) -> Verdict:
        verdict = self.tool_arg_guard(ctx.tenant_id).check(tool, arguments)
        rules = [verdict.rule_id] if verdict.rule_id else []
        await self._record(
            ctx, "guardrail.tool_args", "tool_args", verdict.action, rules, run_id, {"tool": tool}
        )
        return verdict

    def scan_untrusted(self, tenant_id: str, text: str) -> Verdict:
        """Indirect injection: text that came from a tool, document or memory, not the user."""
        finding = self._injection.scan(text)
        if finding.score >= self._policies.get(tenant_id).context_injection_block_at:
            return Verdict(
                action="block", rule_id=finding.rule_ids[0] if finding.rule_ids else "inj"
            )
        return ALLOW

    async def record_context(
        self, ctx: RequestContext, verdict: Verdict, source: str, run_id: str = ""
    ) -> None:
        rules = [verdict.rule_id] if verdict.rule_id else []
        await self._record(
            ctx, "guardrail.context", "context", verdict.action, rules, run_id, {"source": source}
        )
