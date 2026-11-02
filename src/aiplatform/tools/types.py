"""Tool-layer types (layer 06). Manifests are platform-owned: a tool server never declares its
own risk level, roles or limits; it can only provide behaviour for tools the platform registered.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, field_validator

Risk = Literal["read", "write", "destructive"]
ErrorCode = Literal[
    "unknown_tool",
    "invalid_arguments",
    "forbidden_risk",
    "too_many_calls",
    "guardrail_blocked",
    "approval_rejected",
    "approval_expired",
    "outcome_unknown",
    "approval_required",
    "forbidden_role",
    "timeout",
    "backend_error",
    "tool_error",
]
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ToolManifest(BaseModel):
    name: str
    description: str = Field(min_length=1, max_length=1000)
    input_schema: dict[str, Any]
    risk: Risk
    required_roles: frozenset[str] = frozenset()  # any-of; empty means any authenticated user
    timeout_s: float = Field(default=10.0, gt=0, le=120)
    max_output_chars: int = Field(default=4000, gt=0, le=100_000)
    server: str = "tickets"

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not _NAME.match(v):
            raise ValueError("tool names are lowercase letters, digits and underscores")
        return v

    @field_validator("input_schema")
    @classmethod
    def _strict_schema(cls, v: dict[str, Any]) -> dict[str, Any]:
        if v.get("type") != "object":
            raise ValueError("input_schema must describe an object")
        if v.get("additionalProperties") is not False:
            # The model must never be able to smuggle extra arguments (e.g. a tenant_id).
            raise ValueError("input_schema must set additionalProperties: false")
        return v


class ToolIdentity(BaseModel):
    """Who is calling. Comes from the authenticated request, never from model output."""

    tenant_id: str
    user_id: str
    roles: frozenset[str] = frozenset()


class ToolOutput(BaseModel):
    """What a backend returns. `content` is untrusted text."""

    content: str
    is_error: bool = False


class ToolResult(BaseModel):
    ok: bool
    tool: str
    content: str = ""  # untrusted: wrap before showing it to the model
    error_code: ErrorCode | None = None
    truncated: bool = False


class ToolBackendError(Exception):
    """Transport or server failure (as opposed to a tool-level error result)."""


class ToolBackend(Protocol):
    async def list_tools(self) -> list[str]:
        """Names of the tools the backend actually serves."""
        ...

    async def call(
        self, name: str, arguments: dict[str, Any], identity: ToolIdentity, *, timeout_s: float
    ) -> ToolOutput: ...

    async def aclose(self) -> None: ...


def canonical_args_hash(tool: str, arguments: dict[str, Any], tenant_id: str, user_id: str) -> str:
    """Hash binding an approval to the exact tool, arguments, tenant and requesting user."""
    import hashlib
    import json

    blob = json.dumps(
        {"tool": tool, "arguments": arguments, "tenant_id": tenant_id, "user_id": user_id},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ApprovalProof(BaseModel):
    """Issued by the approval service after a human approved this exact call. The registry
    refuses destructive tools without a proof that matches the call being made."""

    approval_id: str
    tenant_id: str
    tool: str
    args_hash: str
