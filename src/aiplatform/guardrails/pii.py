"""PII and secret detection (layer 09). Built-in regex + checksum detector; Presidio is optional.

Entities carry a kind and a span, never the matched text. Checksums (Luhn, IBAN mod 97) keep the
false-positive rate down for numbers that merely look like cards or accounts.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from pydantic import BaseModel

SECRET_KINDS = frozenset(
    {"aws_access_key", "jwt", "bearer_token", "api_key", "private_key", "password_assignment"}
)


class PiiEntity(BaseModel):
    kind: str
    start: int
    end: int

    @property
    def is_secret(self) -> bool:
        return self.kind in SECRET_KINDS


class PiiDetector(Protocol):
    def detect(self, text: str) -> list[PiiEntity]: ...


def luhn_ok(digits: str) -> bool:
    if not 13 <= len(digits) <= 19:
        return False
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        flip = not flip
    return total % 10 == 0


def iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "").upper()
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    try:
        number = "".join(str(int(ch, 36)) for ch in moved)
    except ValueError:
        return False
    return int(number) % 97 == 1


_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_CARD = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
_LONG_NUMBER = re.compile(r"(?<![\w-])(?:\d[ -]?){12,}\d(?![\w-])")  # card-length digit runs
_SSN = re.compile(r"(?<![\w-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-])")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")
_PHONE = re.compile(
    r"(?<![\w-])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)[ .-]?|\d{2,4}[ .-])\d{3,4}[ .-]\d{3,5}(?![\w-])"
)
_SECRETS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("api_key", re.compile(r"\b(?:sk|pk|rk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{16,}\b")),
    (
        "password_assignment",
        re.compile(r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|token)\s*[=:]\s*[^\s,;]{4,}"),
    ),
]


class RegexPiiDetector:
    """Dev adapter and default. Deterministic and offline."""

    def detect(self, text: str) -> list[PiiEntity]:
        found: list[PiiEntity] = []
        for kind, rx in _SECRETS:
            found += [PiiEntity(kind=kind, start=m.start(), end=m.end()) for m in rx.finditer(text)]
        for m in _EMAIL.finditer(text):
            found.append(PiiEntity(kind="email", start=m.start(), end=m.end()))
        for m in _CARD.finditer(text):
            if luhn_ok(re.sub(r"\D", "", m.group(0))):
                found.append(PiiEntity(kind="credit_card", start=m.start(), end=m.end()))
        for m in _SSN.finditer(text):
            found.append(PiiEntity(kind="ssn", start=m.start(), end=m.end()))
        for m in _IBAN.finditer(text):
            if iban_ok(m.group(0)):
                found.append(PiiEntity(kind="iban", start=m.start(), end=m.end()))
        taken = [(e.start, e.end) for e in found]
        for m in _PHONE.finditer(text):
            digits = re.sub(r"\D", "", m.group(0))
            overlaps = any(s < m.end() and m.start() < e for s, e in taken)
            in_long_number = any(
                r.start() <= m.start() and m.end() <= r.end() for r in _LONG_NUMBER.finditer(text)
            )
            if 9 <= len(digits) <= 15 and not overlaps and not in_long_number:
                found.append(PiiEntity(kind="phone", start=m.start(), end=m.end()))
        return _dedupe(found)


def _dedupe(entities: list[PiiEntity]) -> list[PiiEntity]:
    """Drop entities contained in an earlier (longer) one; keep order by position."""
    out: list[PiiEntity] = []
    for e in sorted(entities, key=lambda x: (x.start, -(x.end - x.start))):
        if out and e.start < out[-1].end:
            continue
        out.append(e)
    return out


class PresidioPiiDetector:
    """Optional production adapter. UNVERIFIED: presidio is not installed in the sandbox.

    # VERIFY: AnalyzerEngine().analyze(text=..., language="en") result fields (entity_type,
    # start, end, score) against the installed presidio-analyzer version before relying on this.
    """

    _KIND = {
        "EMAIL_ADDRESS": "email",
        "PHONE_NUMBER": "phone",
        "CREDIT_CARD": "credit_card",
        "US_SSN": "ssn",
        "IBAN_CODE": "iban",
    }

    def __init__(self, min_score: float = 0.6) -> None:
        try:
            from presidio_analyzer import AnalyzerEngine  # type: ignore[import-not-found,unused-ignore]
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise RuntimeError("presidio-analyzer is not installed (optional extra)") from exc
        self._engine: Any = AnalyzerEngine()
        self._min = min_score

    def detect(self, text: str) -> list[PiiEntity]:  # pragma: no cover - needs presidio
        results = self._engine.analyze(text=text, language="en")
        found = [
            PiiEntity(kind=self._KIND[r.entity_type], start=r.start, end=r.end)
            for r in results
            if r.entity_type in self._KIND and r.score >= self._min
        ]
        return _dedupe(found + RegexPiiDetector().detect(text))  # secrets still come from regex


def redact(text: str, entities: list[PiiEntity]) -> str:
    """Replace each entity with `[KIND]`. Entities must not overlap (detect() guarantees it)."""
    out, pos = [], 0
    for e in sorted(entities, key=lambda x: x.start):
        out.append(text[pos : e.start])
        out.append(f"[{e.kind.upper()}]")
        pos = e.end
    out.append(text[pos:])
    return "".join(out)
