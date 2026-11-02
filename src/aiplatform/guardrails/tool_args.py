"""Tool-argument guardrails (layer 09): run BEFORE the approval gate.

A model that has been steered by injected text may try to smuggle data out through tool
arguments (a URL, a secret in a ticket body) or smuggle instructions in. These checks are
independent of the model and of the tool's own schema validation.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

from aiplatform.guardrails.base import ALLOW, Verdict
from aiplatform.guardrails.pii import PiiDetector, RegexPiiDetector
from aiplatform.guardrails.policy import ToolArgPolicy
from aiplatform.guardrails.text import normalise, strip_invisible

_URL = re.compile(r"(?i)\b(?:https?|ftp)://([^/\s:?#@]*@)?([^/\s:?#]+)")
_BARE = re.compile(r"(?i)(?<![\w@.])www\.([a-z0-9.-]+\.[a-z]{2,})")
_SCHEME = re.compile(r"(?i)\b(?:javascript|data|file|vbscript):[^\s]")
_SPOOF = re.compile(r"</?\s*untrusted_context|<\|?(?:im_start|im_end|system)\|?>")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)


def host_allowed(host: str, allowed: list[str]) -> bool:
    h = host.lower().rstrip(".")
    return any(h == a.lower() or h.endswith("." + a.lower()) for a in allowed)


class ToolArgGuard:
    def __init__(self, policy: ToolArgPolicy, detector: PiiDetector | None = None) -> None:
        self._policy = policy
        self._pii = detector or RegexPiiDetector()

    def check(self, tool: str, arguments: Mapping[str, Any]) -> Verdict:
        for raw in _strings(arguments):
            if len(raw) > self._policy.max_string_chars:
                return Verdict(action="block", rule_id="args.too_long")
            text = strip_invisible(raw)
            if _SPOOF.search(normalise(text)):
                return Verdict(action="block", rule_id="args.delimiter_spoof")
            if _SCHEME.search(text):
                return Verdict(action="block", rule_id="args.dangerous_scheme")
            for m in _URL.finditer(text):
                if m.group(1) or not host_allowed(m.group(2), self._policy.allowed_url_hosts):
                    return Verdict(action="block", rule_id="args.url_host")
            for m in _BARE.finditer(text):
                if not host_allowed(m.group(1), self._policy.allowed_url_hosts):
                    return Verdict(action="block", rule_id="args.url_host")
            if self._policy.block_secrets and any(e.is_secret for e in self._pii.detect(text)):
                return Verdict(action="block", rule_id="args.secret")
        return ALLOW
