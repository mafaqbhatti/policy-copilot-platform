"""Persisted agent run and approval models."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from aiplatform.gateway.types import Message, ToolCall

AgentState = Literal["running", "awaiting_approval", "completed", "error", "cancelled"]
ApprovalStatus = Literal[
    "pending", "approved", "executing", "executed", "rejected", "expired", "indeterminate"
]


class AgentRun(BaseModel):
    tenant_id: str
    run_id: str
    user_id: str
    roles: frozenset[str] = frozenset()
    conversation_id: str
    trace_id: str = ""
    state: AgentState = "running"
    user_text: str
    messages: list[Message] = Field(default_factory=list)
    pending_calls: list[ToolCall] = Field(default_factory=list)
    steps_used: int = 0
    final_text: str = ""
    error_code: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    created_at: datetime
    updated_at: datetime


class Approval(BaseModel):
    tenant_id: str
    approval_id: str
    run_id: str
    tool_call_id: str
    tool: str
    arguments: dict[str, Any]
    args_hash: str
    requested_by: str
    approver_roles: list[str]
    separation_of_duties: bool
    status: ApprovalStatus
    created_at: datetime
    expires_at: datetime
    reminder_sent_at: datetime | None = None
    decided_by: str = ""
    decided_at: datetime | None = None
    decision_reason: str = ""
    result: dict[str, Any] | None = None
    executing_since: datetime | None = None
