"""Guardrail decision types shared by input, output and tool-argument guards (layer 09).

Milestone 1 ships only the output-guard interface plus a minimal pattern guard so the
streaming layer (04) can be tested. The full guardrail suite is Milestone 5.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal, Protocol

from pydantic import BaseModel

Action = Literal["allow", "redact", "block", "escalate"]


class Verdict(BaseModel):
    """A guardrail decision. Never carries the raw sensitive text, only the rule id."""

    action: Action = "allow"
    rule_id: str | None = None
    redacted_text: str | None = None  # set when action == "redact"


ALLOW = Verdict()


class OutputGuard(Protocol):
    """Checks (possibly partial) model output. Must be deterministic and side-effect free."""

    def check(self, text: str) -> Verdict: ...


class PatternRule(BaseModel):
    rule_id: str
    pattern: str
    action: Literal["redact", "block"] = "block"
    replacement: str = "[REDACTED]"


class PatternOutputGuard:
    """Minimal regex output guard. Replaced/extended by the full suite in Milestone 5."""

    def __init__(self, rules: Sequence[PatternRule]) -> None:
        self._rules = [(r, re.compile(r.pattern)) for r in rules]

    def check(self, text: str) -> Verdict:
        redacted = text
        redact_rule: str | None = None
        for rule, regex in self._rules:
            if not regex.search(redacted):
                continue
            if rule.action == "block":
                return Verdict(action="block", rule_id=rule.rule_id)
            redacted = regex.sub(rule.replacement, redacted)
            redact_rule = redact_rule or rule.rule_id
        if redact_rule is not None:
            return Verdict(action="redact", rule_id=redact_rule, redacted_text=redacted)
        return ALLOW


class AllowAllGuard:
    def check(self, text: str) -> Verdict:
        return ALLOW
