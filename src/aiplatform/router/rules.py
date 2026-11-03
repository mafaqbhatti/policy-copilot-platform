"""Rule-based router v1 (layer 10): intent and model tier from cheap request features.

Deterministic and explainable: every decision names the rule that made it. Features are counts
and flags, never text, so decisions are safe to log on the trace. Cheaper tiers are
"shadow-only" until `allow_cheaper` is switched on: the decision still records what it would
have chosen, but the standard tier is used. Turn it on only after checking routing accuracy on
evals/datasets/router.jsonl (`make eval`).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

Tier = Literal["fast", "standard", "strong"]
Intent = Literal["smalltalk", "policy_question", "ticket_action"]
_ORDER: dict[str, int] = {"fast": 0, "standard": 1, "strong": 2}

_SMALLTALK = re.compile(
    r"^\s*(?:hi|hello|hey|hiya|good (?:morning|afternoon|evening)|thanks|thank you|thx|ok|okay|"
    r"cool|great|bye|goodbye|see you|how are you|who are you|what can you do|help|"
    r"what is your name|you are (?:great|awesome|helpful))\b"
    r"[\s!.,?]*(?:there|again|so much|a lot)?[\s!.,?]*$",
    re.IGNORECASE,
)
_TICKET = re.compile(
    r"\b(?:create|open|raise|log|file|submit|close|update|reopen|escalate|delete)\b[^.?!\n]{0,30}"
    r"\b(?:ticket|incident|request)s?\b|\bticket\s+[A-Z]-\d+\b",
    re.IGNORECASE,
)
_REASONING = re.compile(
    r"\b(?:step[- ]by[- ]step|compare|contrast|analy[sz]e|evaluate|trade-?offs?|pros and cons|"
    r"why (?:does|did|is|are|would)|explain (?:why|how)|calculate|derive|prove)\b",
    re.IGNORECASE,
)


def classify_intent(text: str) -> Intent:
    if len(text) <= 60 and _SMALLTALK.match(text):
        return "smalltalk"
    if _TICKET.search(text):
        return "ticket_action"
    return "policy_question"


class RouteFeatures(BaseModel):
    chars: int
    turns: int = 0  # prior messages in the conversation
    needs_tools: bool = False
    intent: Intent = "policy_question"
    reasoning: bool = False
    uses_rag: bool = True


def features_for(text: str, *, history_messages: int, needs_tools: bool = False) -> RouteFeatures:
    intent = classify_intent(text)
    return RouteFeatures(
        chars=len(text),
        turns=history_messages,
        needs_tools=needs_tools,
        intent=intent,
        reasoning=bool(_REASONING.search(text)),
        uses_rag=intent != "smalltalk",
    )


class RouteDecision(BaseModel):
    tier: Tier  # the tier actually used
    model: str
    rule_id: str
    intent: Intent
    would_use: Tier  # what the rules chose before the cheaper-tier clamp
    reasons: list[str] = Field(default_factory=list)

    def trace_attributes(self) -> dict[str, str]:
        return {
            "route.tier": self.tier,
            "route.would_use": self.would_use,
            "route.rule": self.rule_id,
            "route.intent": self.intent,
        }


class RuleRouter:
    def __init__(
        self,
        models: dict[Tier, str],
        *,
        allow_cheaper: bool = False,
        long_input_chars: int = 3000,
    ) -> None:
        self._models = models
        self._allow_cheaper = allow_cheaper
        self._long = long_input_chars

    def _pick(self, f: RouteFeatures) -> tuple[Tier, str]:
        if f.needs_tools:
            return (
                ("strong", "tools_reasoning") if f.reasoning else ("standard", "tools_min_standard")
            )
        if f.reasoning:
            return "strong", "reasoning_keywords"
        if f.chars > self._long:
            return "strong", "long_input"
        if f.intent == "smalltalk":
            return "fast", "smalltalk"
        if f.uses_rag:
            return "standard", "grounded_answer"  # answers quoted from documents need quality
        return "standard", "default"

    def route(self, f: RouteFeatures) -> RouteDecision:
        wanted, rule = self._pick(f)
        used: Tier = wanted
        reasons = [rule]
        if _ORDER[wanted] < _ORDER["standard"] and not self._allow_cheaper:
            used = "standard"
            reasons.append("cheaper_tiers_disabled")
        return RouteDecision(
            tier=used, model=self._models[used], rule_id=rule, intent=f.intent,
            would_use=wanted, reasons=reasons,
        )  # fmt: skip
