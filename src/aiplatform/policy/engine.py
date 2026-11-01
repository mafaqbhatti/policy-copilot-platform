"""PolicyEngine: deny by default.

A request is (roles, action, resource, risk). Roles are expanded through `role_inheritance`.
Evaluation order:
1. any matching `deny` rule wins;
2. otherwise the FIRST matching `allow` rule in file order decides (and may carry an approval
   requirement);
3. otherwise deny.
Invariant: a `destructive` tool is never allowed without an approval requirement; if the matched
rule has none, the file's `default_approval` applies, and if that is missing too the call is denied
(a misconfigured policy fails closed). Resources and actions use shell-style wildcards.
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class ApprovalSpec(BaseModel):
    approver_roles: list[str] = Field(min_length=1)
    ttl_s: int = Field(default=3600, ge=60, le=7 * 86400)
    separation_of_duties: bool = True  # the approver must differ from the requester


class Rule(BaseModel):
    id: str
    effect: Literal["allow", "deny"] = "allow"
    roles: list[str] = Field(min_length=1)
    actions: list[str] = Field(min_length=1)
    resources: list[str] = Field(default_factory=lambda: ["*"])
    approval: ApprovalSpec | None = None

    @model_validator(mode="after")
    def _checks(self) -> Rule:
        if self.effect == "deny" and self.approval is not None:
            raise ValueError(f"rule {self.id}: deny rules cannot carry an approval")
        if "*" in self.roles:
            raise ValueError(f"rule {self.id}: wildcard roles are not allowed")
        return self


class PolicyDocument(BaseModel):
    version: int = 1
    role_inheritance: dict[str, list[str]] = Field(default_factory=dict)
    default_approval: ApprovalSpec | None = None
    rules: list[Rule]

    @model_validator(mode="after")
    def _checks(self) -> PolicyDocument:
        ids = [r.id for r in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError("rule ids must be unique")
        # reject inheritance cycles
        for start in self.role_inheritance:
            seen: set[str] = set()
            stack = [start]
            while stack:
                role = stack.pop()
                for parent in self.role_inheritance.get(role, []):
                    if parent == start:
                        raise ValueError(f"role inheritance cycle through {start!r}")
                    if parent not in seen:
                        seen.add(parent)
                        stack.append(parent)
        return self


class Decision(BaseModel):
    allowed: bool
    reason: str
    rule_id: str = ""
    requires_approval: bool = False
    approval: ApprovalSpec | None = None


class PolicyEngine:
    def __init__(self, doc: PolicyDocument) -> None:
        self._doc = doc

    @classmethod
    def from_file(cls, path: Path) -> PolicyEngine:
        return cls(PolicyDocument.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))))

    def expand_roles(self, roles: Iterable[str]) -> frozenset[str]:
        out: set[str] = set()
        stack = list(roles)
        while stack:
            role = stack.pop()
            if role in out:
                continue
            out.add(role)
            stack.extend(self._doc.role_inheritance.get(role, []))
        return frozenset(out)

    @staticmethod
    def _matches(patterns: Iterable[str], value: str) -> bool:
        return any(fnmatchcase(value, p) for p in patterns)

    def decide(
        self,
        roles: Iterable[str],
        action: str,
        resource: str = "*",
        *,
        risk: Literal["read", "write", "destructive"] | None = None,
    ) -> Decision:
        held = self.expand_roles(roles)
        matched = [
            r
            for r in self._doc.rules
            if held & set(r.roles)
            and self._matches(r.actions, action)
            and self._matches(r.resources, resource)
        ]
        for r in matched:
            if r.effect == "deny":
                return Decision(allowed=False, reason="explicit deny", rule_id=r.id)
        for r in matched:
            approval = r.approval
            if risk == "destructive" and approval is None:
                approval = self._doc.default_approval
                if approval is None:
                    return Decision(
                        allowed=False,
                        reason="destructive action without an approval policy",
                        rule_id=r.id,
                    )
            return Decision(
                allowed=True,
                reason="allowed",
                rule_id=r.id,
                requires_approval=approval is not None,
                approval=approval,
            )
        return Decision(allowed=False, reason="no matching allow rule (default deny)")

    def may_approve(
        self,
        approval: ApprovalSpec,
        approver_roles: Iterable[str],
        approver_id: str,
        requester_id: str,
    ) -> tuple[bool, str]:
        if approval.separation_of_duties and approver_id == requester_id:
            return False, "requester cannot approve their own request"
        if not (self.expand_roles(approver_roles) & set(approval.approver_roles)):
            return False, "approver lacks a required role"
        return True, "ok"
