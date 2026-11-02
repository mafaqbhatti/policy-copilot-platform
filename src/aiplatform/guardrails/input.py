"""Input guardrail: length, banned topics, PII policy, prompt-injection heuristics (layer 09).

Order: normalise, length, banned topics, injection, PII. The most severe decision wins:
block > escalate > redact > allow. Verdicts carry rule ids and entity COUNTS, never raw text.
`escalate` means "refuse now and leave an audit entry for human review".
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from aiplatform.guardrails.base import Action
from aiplatform.guardrails.injection import RuleInjectionDetector
from aiplatform.guardrails.pii import PiiDetector, RegexPiiDetector, redact
from aiplatform.guardrails.policy import GuardrailPolicy
from aiplatform.guardrails.text import normalise, strip_invisible

DEFAULT_BLOCK_REPLY = "I can't help with that request."
ESCALATE_REPLY = (
    "I can't process that request as written. It has been flagged for review. "
    "Please rephrase, or contact IT support."
)


class InputVerdict(BaseModel):
    action: Action = "allow"
    rule_ids: list[str] = Field(default_factory=list)
    text: str = ""  # cleaned (and redacted) text to use downstream; empty when blocked
    reply: str = ""  # user-facing message when blocked or escalated
    entities: dict[str, int] = Field(default_factory=dict)
    injection_score: float = 0.0

    @property
    def allowed(self) -> bool:
        return self.action in ("allow", "redact")


_RANK: dict[str, int] = {"allow": 0, "redact": 1, "escalate": 2, "block": 3}


class InputGuard:
    def __init__(
        self,
        detector: PiiDetector | None = None,
        injection: RuleInjectionDetector | None = None,
    ) -> None:
        self._pii = detector or RegexPiiDetector()
        self._injection = injection or RuleInjectionDetector()

    def check(self, text: str, policy: GuardrailPolicy) -> InputVerdict:
        if len(text) > policy.max_input_chars:
            return InputVerdict(
                action="block", rule_ids=["input.too_long"], reply=DEFAULT_BLOCK_REPLY
            )
        clean = strip_invisible(text)
        norm = normalise(clean)
        for topic in policy.banned_topics:
            if any(re.search(p, norm) for p in topic.patterns):
                return InputVerdict(
                    action="block", rule_ids=[f"topic.{topic.topic_id}"], reply=topic.reply
                )
        found = self._injection.scan(clean)
        action: Action = "allow"
        rules = list(found.rule_ids)
        if found.score >= policy.injection_block_at:
            action = "block"
        elif found.score >= policy.injection_escalate_at:
            action = "escalate"
        entities = self._pii.detect(clean)
        counts: dict[str, int] = {}
        to_redact = []
        for e in entities:
            counts[e.kind] = counts.get(e.kind, 0) + 1
            decision = policy.input_action(e.kind)
            if decision == "allow":
                continue
            rules.append(f"pii.{e.kind}")
            if decision == "block":
                action = "block"
            else:
                to_redact.append(e)
                if _RANK[action] < _RANK["redact"]:
                    action = "redact"
        if action == "block":
            return InputVerdict(
                action="block", rule_ids=rules, reply=DEFAULT_BLOCK_REPLY, entities=counts,
                injection_score=found.score,
            )  # fmt: skip
        if action == "escalate":
            return InputVerdict(
                action="escalate", rule_ids=rules, reply=ESCALATE_REPLY, entities=counts,
                injection_score=found.score,
            )  # fmt: skip
        out = redact(clean, to_redact) if to_redact else clean
        return InputVerdict(
            action=action, rule_ids=rules, text=out, entities=counts, injection_score=found.score
        )
