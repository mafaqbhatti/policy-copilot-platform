"""Token counting for context budgets.

`ApproxTokenCounter` is an ESTIMATE (characters / chars_per_token). Provider tokenizers differ,
so budgets must leave headroom; the real usage reported by the provider is what is billed and
recorded. A provider-exact counter can be added behind the same Protocol.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Protocol

from aiplatform.gateway.types import Message

_MESSAGE_OVERHEAD = 4


class TokenCounter(Protocol):
    def count_text(self, text: str) -> int: ...

    def count_message(self, message: Message) -> int: ...


class ApproxTokenCounter:
    def __init__(self, chars_per_token: float = 4.0) -> None:
        if chars_per_token <= 0:
            raise ValueError("chars_per_token must be positive")
        self._cpt = chars_per_token

    def count_text(self, text: str) -> int:
        return math.ceil(len(text) / self._cpt) if text else 0

    def count_message(self, message: Message) -> int:
        total = _MESSAGE_OVERHEAD + self.count_text(message.content)
        for call in message.tool_calls:
            total += self.count_text(call.name) + self.count_text(str(call.arguments))
        return total


def count_messages(counter: TokenCounter, messages: Sequence[Message]) -> int:
    return sum(counter.count_message(m) for m in messages)
