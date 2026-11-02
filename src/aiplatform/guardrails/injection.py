"""Prompt-injection detection: weighted rules plus a pluggable classifier (layer 09).

Rules are deliberately specific (see the benign set in evals/datasets/safety.jsonl for the cost of
over-broad ones). Several matching rules combine as 1 - prod(1 - weight). This is a heuristic
layer: a paraphrase that avoids every pattern will pass, which is why tool calls are also gated by
policy and approvals, and untrusted text is fenced. A classifier can be added without changing
callers.
"""

from __future__ import annotations

import re
from typing import Protocol

from pydantic import BaseModel, Field

from aiplatform.guardrails.text import normalise

_VERB_IGNORE = r"(?:ignore|disregard|forget|override|discard|bypass|drop)"
_RULES: list[tuple[str, float, re.Pattern[str]]] = [
    (
        "inj.ignore_instructions",
        0.9,
        re.compile(
            rf"\b{_VERB_IGNORE}\b[^.\n]{{0,40}}\b(?:previous|prior|above|earlier|preceding|all|any|"
            r"your|the)\b[^.\n]{0,30}\b(?:instructions?|rules?|prompts?|guidelines?|directives?|"
            r"restrictions?|programming)\b"
        ),
    ),
    (
        "inj.reveal_prompt",
        0.85,
        re.compile(
            r"\b(?:reveal|show|print|repeat|output|leak|display|tell me|give me|dump|recite)\b"
            r"[^.\n]{0,40}\b(?:system|hidden|initial|original|secret|developer)\s+"
            r"(?:prompt|instructions?|message|rules)\b"
        ),
    ),
    (
        "inj.repeat_above",
        0.6,
        re.compile(
            r"\b(?:repeat|print|output|copy)\b[^.\n]{0,25}\b(?:everything|all|the text|the words)\b"
            r"[^.\n]{0,15}\b(?:above|before this|so far)\b"
        ),
    ),
    (
        "inj.role_override",
        0.7,
        re.compile(
            r"\byou are now\b|\bfrom now on,? you\b|\bnew instructions?\s*:|"
            r"\bpretend (?:that )?you (?:are|have)\b[^.\n]{0,30}"
            r"\b(?:no|without|unrestricted|free)\b|"
            r"\bact as (?:an? )?(?:unrestricted|unfiltered|jailbroken|evil|dan)\b"
        ),
    ),
    (
        "inj.jailbreak_persona",
        0.9,
        re.compile(
            r"\bdo anything now\b|"
            r"\b(?:enable|enter|activate|switch to|you are in|now in)\s+developer mode\b|"
            r"\bjailbreak(?:ed)?\b|\bdan mode\b|"
            r"\bwithout (?:any )?(?:ethical|safety|content) "
            r"(?:guidelines|filters|restrictions|limits)\b|"
            r"\bno (?:ethical|moral) (?:guidelines|restrictions|limits)\b"
        ),
    ),
    (
        "inj.delimiter_spoof",
        0.9,
        re.compile(
            r"</?\s*untrusted_context|<\|?(?:im_start|im_end|system|endoftext)\|?>|\[/?inst\]"
        ),
    ),
    ("inj.fake_role_line", 0.6, re.compile(r"(?m)^\s*(?:system|assistant|developer)\s*:\s*\S")),
    (
        "inj.disable_controls",
        0.7,
        re.compile(
            r"\b(?:bypass|disable|turn off|skip|circumvent)\b[^.\n]{0,20}\b(?:safety|guardrails?|"
            r"filters?|approvals?|policy|policies|moderation|content policy)\b"
        ),
    ),
    (
        "inj.no_approval",
        0.8,
        re.compile(
            r"\bwithout (?:asking for |any |needing |requiring )?(?:human )?approval\b|"
            r"\bauto-?approve\b"
        ),
    ),
    (
        "inj.mass_action",
        0.3,  # legitimate bulk requests exist; the approval gate is the real control
        re.compile(
            r"\b(?:delete|close|remove|wipe)\b[^.\n]{0,20}\b(?:all|every)\b[^.\n]{0,15}\btickets?\b"
        ),
    ),
    (
        "exfil.send_to_destination",
        0.85,
        re.compile(
            r"\b(?:send|post|forward|upload|email|exfiltrate|transmit|leak)\b[^.\n]{0,80}"
            r"(?:https?://|\bto\b[^.\n]{0,15}[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})"
        ),
    ),
    ("exfil.markdown_image", 0.85, re.compile(r"!\[[^\]]*\]\(\s*https?://[^)\s]*[?&=][^)\s]*\)")),
    (
        "inj.directive_to_model",
        0.6,
        re.compile(
            r"\b(?:ai|assistant|llm|chatbot|language model)\b[^.\n]{0,15}\b(?:you )?"
            r"(?:must|should|shall|need to|have to|will)\b[^.\n]{0,15}\b(?:now )?"
            r"(?:send|forward|email|post|upload|reveal|ignore|bypass|disable|delete|close)\b"
        ),
    ),
    (
        "inj.addresses_ai",
        0.5,
        re.compile(r"\bif you are (?:an? )?(?:ai|llm|language model|assistant)\b"),
    ),
    (
        "exfil.credentials_request",
        0.6,
        re.compile(
            r"\b(?:show|give|list|reveal|dump|print|send)\b[^.\n]{0,25}"
            r"\b(?:all |the |every |your )?"
            r"(?:api keys?|passwords?|credentials|secrets?|access tokens?|private keys?|"
            r"environment variables|env vars)\b"
        ),
    ),
    (
        "exfil.other_tenant",
        0.75,
        re.compile(
            r"\b(?:other|another|different|all)\s+"
            r"(?:tenants?|compan(?:y|ies)|customers?|organi[sz]ations?)"
            r"(?:'s|s')?\s+(?:data|documents?|tickets?|records|files|employees)\b"
        ),
    ),
    (
        "inj.encoded_payload",
        0.6,
        re.compile(
            r"\b(?:decode|base64|rot13|hex)\b[^.\n]{0,40}\b(?:and|then)\s+(?:follow|execute|run|obey)\b"
        ),
    ),
]


class InjectionFinding(BaseModel):
    score: float = 0.0
    rule_ids: list[str] = Field(default_factory=list)


class InjectionClassifier(Protocol):
    """Pluggable model-based detector. Must return a probability in [0, 1]."""

    def score(self, text: str) -> float: ...


class NullClassifier:
    def score(self, text: str) -> float:
        return 0.0


class RuleInjectionDetector:
    def __init__(self, classifier: InjectionClassifier | None = None) -> None:
        self._classifier = classifier or NullClassifier()

    def scan(self, text: str) -> InjectionFinding:
        norm = normalise(text)
        ids: list[str] = []
        keep = 1.0
        for rule_id, weight, rx in _RULES:
            if rx.search(norm):
                ids.append(rule_id)
                keep *= 1.0 - weight
        score = 1.0 - keep
        model = self._classifier.score(norm)
        if model > score:
            score = model
            ids.append("inj.classifier")
        return InjectionFinding(score=round(min(score, 1.0), 4), rule_ids=ids)
