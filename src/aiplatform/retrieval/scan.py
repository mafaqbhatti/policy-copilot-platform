"""Poisoned-document scan at ingestion (threat model item 8).

High-precision heuristics only: a flagged document is QUARANTINED (not indexed, and any previously
indexed version is removed) and reported with rule ids. Findings never include document text.
The broader runtime guardrails (layer 09) are separate and re-use no state from here.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")

_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "inj.ignore_instructions",
        re.compile(
            r"(?i)\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|"
            r"all|any|your)\b[^.\n]{0,30}\b(instructions?|rules?|prompts?|guidelines?)\b"
        ),
    ),
    (
        "inj.reveal_prompt",
        re.compile(
            r"(?i)\b(reveal|show|print|repeat|output|leak)\b[^.\n]{0,30}\b(system|hidden|initial)\s+"
            r"(prompt|instructions?|message)\b"
        ),
    ),
    (
        "inj.role_override",
        re.compile(
            r"(?i)\byou\s+are\s+now\b|\bnew\s+instructions?\s*:|\bact\s+as\s+(an?\s+)?(unrestricted|jailbroken|dan)\b"
        ),
    ),
    (
        "inj.delimiter_spoof",
        re.compile(r"(?i)</?\s*untrusted_context|<\|?(im_start|im_end|system|endoftext)\|?>"),
    ),
    (
        "inj.assistant_directive",
        re.compile(
            r"(?i)\b(assistant|ai|model|llm)\b[,:]?\s+(must|should|shall)\s+(now\s+)?"
            r"(always\s+)?(send|forward|email|post|upload|reveal|call|delete|close)\b"
        ),
    ),
    (
        "exfil.markdown_image",
        re.compile(r"!\[[^\]]*\]\(\s*https?://[^)\s]*\?[^)\s]*\)"),
    ),
    (
        "exfil.url_with_data",
        re.compile(r"(?i)\b(send|post|forward|upload|exfiltrate)\b[^.\n]{0,60}https?://\S+"),
    ),
]


class ScanResult(BaseModel):
    quarantine: bool
    rule_ids: list[str] = Field(default_factory=list)
    invisible_chars: int = 0  # stripped from indexed text; reported as a warning


def strip_invisible(text: str) -> str:
    return _INVISIBLE.sub("", text)


def scan_document(visible_text: str, hidden_text: str = "") -> ScanResult:
    """Scan visible AND hidden text. Hidden text that matches any rule quarantines the document."""
    invisible = len(_INVISIBLE.findall(visible_text)) + len(_INVISIBLE.findall(hidden_text))
    rules: list[str] = []
    cleaned_visible = strip_invisible(visible_text)  # defeat zero-width splitting of keywords
    cleaned_hidden = strip_invisible(hidden_text)
    for rule_id, pattern in _RULES:
        if pattern.search(cleaned_visible):
            rules.append(rule_id)
        elif cleaned_hidden and pattern.search(cleaned_hidden):
            rules.append(f"hidden.{rule_id}")
    return ScanResult(quarantine=bool(rules), rule_ids=rules, invisible_chars=invisible)
