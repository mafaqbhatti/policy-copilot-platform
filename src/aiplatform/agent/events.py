"""Typed SSE events (layer 04) and the SSE wire format."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class _Base(BaseModel):
    run_id: str
    seq: int = 0


class TokenEvent(_Base):
    type: Literal["token"] = "token"
    text: str


class ToolCallEvent(_Base):
    type: Literal["tool_call"] = "tool_call"
    call_id: str
    tool: str
    arguments: dict[str, Any]


class ApprovalRequiredEvent(_Base):
    type: Literal["approval_required"] = "approval_required"
    approval_id: str
    tool: str
    arguments: dict[str, Any]
    requester: str
    reason: str


class ToolResultEvent(_Base):
    type: Literal["tool_result"] = "tool_result"
    call_id: str
    tool: str
    ok: bool
    content: str


class RetractEvent(_Base):
    type: Literal["retract"] = "retract"
    reason: str
    replacement_text: str


class ErrorEvent(_Base):
    type: Literal["error"] = "error"
    code: str
    message: str


class WarningEvent(_Base):
    """Non-fatal notice shown before any text, e.g. document search is down (seq 0)."""

    type: Literal["warning"] = "warning"
    code: str
    message: str


class DoneUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_estimate_usd: float | None = None


RunStatus = Literal["completed", "error", "cancelled", "blocked"]


class CitationInfo(BaseModel):
    number: int
    chunk_id: str
    source: str
    title: str
    heading: str


class DoneEvent(_Base):
    type: Literal["done"] = "done"
    status: RunStatus
    usage: DoneUsage = Field(default_factory=DoneUsage)
    citations: list[CitationInfo] = Field(default_factory=list)


Event = Annotated[
    TokenEvent
    | ToolCallEvent
    | ApprovalRequiredEvent
    | ToolResultEvent
    | RetractEvent
    | ErrorEvent
    | WarningEvent
    | DoneEvent,
    Field(discriminator="type"),
]

EVENT_TYPES = (
    "token",
    "tool_call",
    "approval_required",
    "tool_result",
    "retract",
    "error",
    "warning",
    "done",
)


def to_sse(event: _Base) -> str:
    """Serialize an event as one SSE frame."""
    data = event.model_dump_json()
    return f"event: {event.type}\ndata: {data}\n\n"  # type: ignore[attr-defined]


HEARTBEAT_FRAME = ": ping\n\n"
