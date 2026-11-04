"""DemoLLMProvider: a keyword-driven stand-in for a model, so the demo runs with no API key.

It is NOT a language model. It answers a question by quoting the top retrieved passages with their
citation numbers, and turns plain ticket requests ("close ticket T-2") into tool calls. Everything
around it (retrieval, permissions, guardrails, approvals, audit) is the real platform code, which is
what the demo shows. Scripted steps (tests) still win over the keyword behavior.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from aiplatform.gateway.fake import FakeLLMProvider, FakeStep
from aiplatform.gateway.types import Message, ToolCall

_BLOCK = re.compile(
    r"<untrusted_context[^>]*>\n\[(\d{1,3})\][^\n]*\n(.*?)\n</untrusted_context>", re.S
)
_TICKET = re.compile(r"\b([A-Z]{1,5}-\d{1,6})\b")
_QUOTE_CHARS = 420


class DemoLLMProvider(FakeLLMProvider):
    name = "demo"

    def _next_step(self, messages: Sequence[Message], model: str = "") -> FakeStep:
        if self._script or self._model_scripts.get(model):
            return super()._next_step(messages, model)
        last = messages[-1] if messages else None
        if last is not None and last.role == "tool":
            return FakeStep(text=_summarize_tool_result(last.content))
        user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        if self._offered_tools:
            call = _plan_tool_call(user, set(self._offered_tools))
            if call is not None:
                return FakeStep(tool_calls=[call])
        quotes = _quote_passages(messages)
        if quotes:
            return FakeStep(text=quotes)
        return FakeStep(text="I can help with HR and IT policy questions and with support tickets.")


def _quote_passages(messages: Sequence[Message]) -> str:
    found: list[tuple[int, str]] = []
    for m in messages:
        if m.role == "system":
            continue
        found.extend((int(n), body.strip()) for n, body in _BLOCK.findall(m.content))
    found.sort()
    parts = []
    for number, body in found[:2]:
        text = " ".join(body.split())
        if len(text) > _QUOTE_CHARS:
            text = text[:_QUOTE_CHARS].rsplit(" ", 1)[0] + "..."
        parts.append(f"{text} [{number}]")
    return "\n\n".join(parts)


def _summarize_tool_result(content: str) -> str:
    start, end = content.find("{"), content.rfind("}")
    try:
        data: Any = json.loads(content[start : end + 1]) if 0 <= start < end else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return "Done."
    if data.get("error"):
        return f"The tool reported a problem: {str(data['error'])[:200]}"
    ticket = data.get("ticket")
    if isinstance(ticket, dict):
        return (
            f"Ticket {ticket.get('ticket_id')}: {ticket.get('title')} "
            f"(status {ticket.get('status')}, priority {ticket.get('priority')})."
        )
    tickets = data.get("tickets")
    if isinstance(tickets, list):
        return f"I found {len(tickets)} ticket(s)."
    return "Done."


def _plan_tool_call(message: str, tools: set[str]) -> ToolCall | None:
    text = message.lower()
    m = _TICKET.search(message)
    tid = m.group(1) if m else None
    if re.search(r"\b(do not|don't|never|should i)\b", text):
        return None

    def make(name: str, **args: Any) -> ToolCall | None:
        return ToolCall(id="demo-1", name=name, arguments=args) if name in tools else None

    if tid and re.search(r"\b(delete|remove)\b", text):
        return make("tickets_delete", ticket_id=tid)
    if tid and re.search(r"\b(close|resolve)\b", text):
        return make("tickets_close", ticket_id=tid)
    if tid and re.search(r"\b(update|add a note|set priority)\b", text):
        return make("tickets_update", ticket_id=tid, description=message[:400])
    if re.search(r"\b(create|open|file|raise|log)\b.*\bticket\b|\bnew ticket\b", text):
        return make("tickets_create", title=message[:200])
    if tid and re.search(r"\b(show|status|details|what is)\b", text):
        return make("tickets_get", ticket_id=tid)
    if re.search(r"\btickets?\b", text) and re.search(r"\b(search|find|list|my|show)\b", text):
        return make("tickets_search")
    return None
