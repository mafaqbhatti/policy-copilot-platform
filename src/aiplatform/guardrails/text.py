"""Text normalisation shared by the guardrail detectors.

Detectors run on a normalised copy so that zero-width splitting, full-width letters and simple
look-alike or leetspeak substitutions do not hide a pattern. Findings never keep the text.
"""

from __future__ import annotations

import re
import unicodedata

_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿­]")
_SPACES = re.compile(r"[ \t\r\f\v]+")
# Cyrillic and Greek letters that are visually identical to Latin ones.
_CONFUSABLES = str.maketrans(
    {
        "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i",
        "ј": "j", "ѕ": "s", "ԁ": "d", "ο": "o", "ν": "v", "α": "a", "ι": "i", "κ": "k",
    }
)  # fmt: skip
_LEET = str.maketrans(
    {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}
)
_TOKEN = re.compile(r"\S+")


def strip_invisible(text: str) -> str:
    return _INVISIBLE.sub("", text)


def _deleet_token(match: re.Match[str]) -> str:
    tok = match.group(0)
    if "://" in tok or tok.startswith("www.") or re.search(r"@[\w-]+\.", tok):
        return tok  # addresses are matched as written; leetspeak mapping would corrupt them
    has_letter = any(ch.isalpha() for ch in tok)
    has_leet = any(ch in "013457@$" for ch in tok)
    # only tokens that mix letters and look-alike digits ("1gn0re"), never plain numbers
    return tok.translate(_LEET) if has_letter and has_leet else tok


def normalise(text: str) -> str:
    """NFKC, no invisible characters, confusables folded, leetspeak undone, lower case."""
    out = unicodedata.normalize("NFKC", strip_invisible(text)).translate(_CONFUSABLES)
    out = _TOKEN.sub(_deleet_token, out)
    return _SPACES.sub(" ", out).casefold()
