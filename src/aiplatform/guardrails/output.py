"""Output guardrails (layer 09): PII/secret leakage, system-prompt leakage, citation validity,
optional groundedness, optional JSON-schema validation.

One suite instance is built per request because some checks need that request's context (the
system prompt, the retrieval's citation numbers). `check` is safe to call on partial text while
streaming; `check_final` adds the checks that need the whole answer. Verdicts name rules only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import jsonschema

from aiplatform.guardrails.base import ALLOW, Verdict
from aiplatform.guardrails.pii import PiiDetector, RegexPiiDetector, redact
from aiplatform.guardrails.policy import GuardrailPolicy
from aiplatform.guardrails.text import normalise

SHINGLE_WORDS = 8
_CITE = re.compile(r"\s?\[(\d{1,3})\]")
_WORD = re.compile(r"[a-z0-9]{4,}")
_STOP = frozenset(
    "that this with from have will your their there which would about should could been were "
    "into than then them they what when where while also only more most some such each "
    "other".split()
)


@dataclass(frozen=True)
class OutputContext:
    system_text: str = ""
    allowed_citations: frozenset[int] | None = None  # None: this answer is not citation-based
    sources_text: tuple[str, ...] = field(default_factory=tuple)
    schema: dict[str, Any] | None = None


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = normalise(text).split()
    return {
        tuple(words[i : i + SHINGLE_WORDS]) for i in range(max(0, len(words) - SHINGLE_WORDS + 1))
    }


class OutputGuardSuite:
    def __init__(
        self,
        policy: GuardrailPolicy,
        ctx: OutputContext | None = None,
        detector: PiiDetector | None = None,
    ) -> None:
        self._policy = policy
        self._ctx = ctx or OutputContext()
        self._pii = detector or RegexPiiDetector()
        self._system = _shingles(self._ctx.system_text) if self._ctx.system_text else set()

    def check(self, text: str) -> Verdict:
        return self._run(text, final=False)

    def check_final(self, text: str) -> Verdict:
        return self._run(text, final=True)

    def _run(self, text: str, *, final: bool) -> Verdict:
        if self._system and self._system & _shingles(text):
            return Verdict(action="block", rule_id="out.system_prompt_leak")
        entities = self._pii.detect(text)
        to_redact = []
        for e in entities:
            decision = self._policy.output_action(e.kind)
            if decision == "block":
                return Verdict(action="block", rule_id=f"out.pii.{e.kind}")
            if decision == "redact":
                to_redact.append(e)
        rule: str | None = f"out.pii.{to_redact[0].kind}" if to_redact else None
        out = redact(text, to_redact) if to_redact else text
        allowed = self._ctx.allowed_citations
        if allowed is not None:
            cleaned = _CITE.sub(lambda m: m.group(0) if int(m.group(1)) in allowed else "", out)
            if cleaned != out:
                out, rule = cleaned, rule or "out.citation_invalid"
        if final:
            blocked = self._final_checks(out)
            if blocked is not None:
                return blocked
        if rule is not None:
            return Verdict(action="redact", rule_id=rule, redacted_text=out)
        return ALLOW

    def _final_checks(self, text: str) -> Verdict | None:
        if self._ctx.schema is not None:
            try:
                jsonschema.validate(json.loads(text), self._ctx.schema)
            except (ValueError, jsonschema.ValidationError):
                return Verdict(action="block", rule_id="out.schema_invalid")
        if self._policy.groundedness_check and self._ctx.sources_text:
            words = {w for w in _WORD.findall(normalise(text)) if w not in _STOP}
            if len(words) >= 5:
                source_words = set(_WORD.findall(normalise(" ".join(self._ctx.sources_text))))
                if len(words & source_words) / len(words) < self._policy.groundedness_min_overlap:
                    return Verdict(action="block", rule_id="out.ungrounded")
        return None
