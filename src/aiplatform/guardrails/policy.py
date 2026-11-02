"""Per-tenant guardrail policy, loaded from YAML (trusted, admin-managed)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

PiiAction = Literal["allow", "redact", "block"]


class BannedTopic(BaseModel):
    topic_id: str
    patterns: list[str] = Field(min_length=1)
    reply: str = "I can't help with that topic here."

    @field_validator("patterns")
    @classmethod
    def _compile(cls, value: list[str]) -> list[str]:
        for p in value:
            try:
                re.compile(p)  # fail at startup, not at request time
            except re.error as exc:
                raise ValueError(f"invalid banned-topic pattern {p!r}: {exc}") from exc
        return value


class ToolArgPolicy(BaseModel):
    """Limits on what the model may put into tool arguments (checked before the approval gate)."""

    allowed_url_hosts: list[str] = Field(default_factory=list)  # "a.com" also allows "x.a.com"
    max_string_chars: int = Field(default=4000, gt=0)
    block_secrets: bool = True


class GuardrailPolicy(BaseModel):
    max_input_chars: int = Field(default=8000, gt=0)
    input_pii: dict[str, PiiAction] = Field(default_factory=dict)
    input_pii_default: PiiAction = "allow"
    output_pii: dict[str, PiiAction] = Field(default_factory=dict)
    output_pii_default: PiiAction = "allow"
    injection_block_at: float = Field(default=0.8, ge=0, le=1)
    injection_escalate_at: float = Field(default=0.5, ge=0, le=1)
    context_injection_block_at: float = Field(default=0.8, ge=0, le=1)
    banned_topics: list[BannedTopic] = Field(default_factory=list)
    tool_args: ToolArgPolicy = Field(default_factory=ToolArgPolicy)
    groundedness_check: bool = False
    groundedness_min_overlap: float = Field(default=0.2, ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> GuardrailPolicy:
        if self.injection_escalate_at > self.injection_block_at:
            raise ValueError("injection_escalate_at must not exceed injection_block_at")
        return self

    def input_action(self, kind: str) -> PiiAction:
        return self.input_pii.get(kind, self.input_pii_default)

    def output_action(self, kind: str) -> PiiAction:
        return self.output_pii.get(kind, self.output_pii_default)


class GuardrailPolicyProvider:
    """`default:` applies to all tenants; `tenants.<id>:` overrides keys (PII maps merge)."""

    def __init__(
        self,
        default: GuardrailPolicy | None = None,
        tenants: dict[str, GuardrailPolicy] | None = None,
    ) -> None:
        self._default = default or GuardrailPolicy()
        self._tenants = tenants or {}

    @classmethod
    def from_file(cls, path: Path) -> GuardrailPolicyProvider:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        base = raw.get("default") or {}
        tenants: dict[str, GuardrailPolicy] = {}
        for tid, override in (raw.get("tenants") or {}).items():
            merged = {**base, **override}
            for key in ("input_pii", "output_pii", "tool_args"):
                merged[key] = {**base.get(key, {}), **override.get(key, {})}
            tenants[str(tid)] = GuardrailPolicy.model_validate(merged)
        return cls(GuardrailPolicy.model_validate(base), tenants)

    def get(self, tenant_id: str) -> GuardrailPolicy:
        return self._tenants.get(tenant_id, self._default)
