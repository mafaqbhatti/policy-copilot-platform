from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from aiplatform.policy.engine import PolicyDocument, PolicyEngine

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def engine() -> PolicyEngine:
    return PolicyEngine.from_file(ROOT / "config" / "policy.yaml")


E, A, ADM, HR = ["employee"], ["it-agent"], ["it-admin"], ["hr-staff"]

# (roles, action, resource, risk, allowed, needs_approval)
MATRIX = [
    # chat and memory
    (E, "chat", "*", None, True, False),
    (A, "chat", "*", None, True, False),
    ([], "chat", "*", None, False, False),
    (["stranger"], "chat", "*", None, False, False),
    (E, "memory.write", "*", None, True, False),
    # read tools
    (E, "tool.invoke", "tickets_search", "read", True, False),
    (E, "tool.invoke", "tickets_get", "read", True, False),
    ([], "tool.invoke", "tickets_get", "read", False, False),
    (["stranger"], "tool.invoke", "tickets_get", "read", False, False),
    # write tools
    (E, "tool.invoke", "tickets_create", "write", True, False),
    (E, "tool.invoke", "tickets_update", "write", True, False),
    (HR, "tool.invoke", "tickets_create", "write", True, False),  # inherits employee
    # close: needs approval for everyone who may request it
    (E, "tool.invoke", "tickets_close", "destructive", True, True),
    (A, "tool.invoke", "tickets_close", "destructive", True, True),
    # delete: agents and up only, always with approval
    (E, "tool.invoke", "tickets_delete", "destructive", False, False),
    (HR, "tool.invoke", "tickets_delete", "destructive", False, False),
    (A, "tool.invoke", "tickets_delete", "destructive", True, True),
    (ADM, "tool.invoke", "tickets_delete", "destructive", True, True),
    # unknown tools and actions are denied for everybody
    (ADM, "tool.invoke", "tickets_drop_database", "destructive", False, False),
    (ADM, "tool.invoke", "shell_exec", "write", False, False),
    (ADM, "database.dump", "*", None, False, False),
    # approvals and audit
    (E, "approval.decide", "*", None, False, False),
    (A, "approval.decide", "*", None, True, False),
    (A, "audit.read", "*", None, False, False),
    (ADM, "audit.read", "*", None, True, False),
]


@pytest.mark.parametrize("roles,action,resource,risk,allowed,approval", MATRIX)
def test_permission_matrix(
    engine: PolicyEngine,
    roles: list[str],
    action: str,
    resource: str,
    risk: str | None,
    allowed: bool,
    approval: bool,
) -> None:
    d = engine.decide(roles, action, resource, risk=risk)  # type: ignore[arg-type]
    assert d.allowed is allowed, d
    assert d.requires_approval is approval
    if not allowed:
        assert not d.requires_approval and d.approval is None


def test_approver_roles_and_separation_of_duties(engine: PolicyEngine) -> None:
    close = engine.decide(E, "tool.invoke", "tickets_close", risk="destructive")
    assert close.approval is not None
    ok, _ = engine.may_approve(close.approval, A, "ivy", "alice")
    assert ok
    ok, why = engine.may_approve(close.approval, A, "ivy", "ivy")
    assert not ok and "own request" in why
    ok, why = engine.may_approve(close.approval, E, "bob", "alice")
    assert not ok and "role" in why
    delete = engine.decide(A, "tool.invoke", "tickets_delete", risk="destructive")
    assert delete.approval is not None
    assert not engine.may_approve(delete.approval, A, "ivy", "alice")[0]  # agents cannot approve
    assert engine.may_approve(delete.approval, ADM, "root", "alice")[0]  # admin inherits agent


def doc(**kw: object) -> PolicyDocument:
    base: dict[str, object] = {"rules": []}
    base.update(kw)
    return PolicyDocument.model_validate(base)


def test_explicit_deny_beats_allow_regardless_of_order() -> None:
    d = doc(
        rules=[
            {"id": "a", "roles": ["employee"], "actions": ["tool.invoke"], "resources": ["t_*"]},
            {
                "id": "d",
                "effect": "deny",
                "roles": ["contractor"],
                "actions": ["tool.invoke"],
                "resources": ["t_delete"],
            },
        ],
        role_inheritance={"contractor": ["employee"]},
    )
    e = PolicyEngine(d)
    assert e.decide(["contractor"], "tool.invoke", "t_read").allowed
    denied = e.decide(["contractor"], "tool.invoke", "t_delete")
    assert not denied.allowed and denied.rule_id == "d"
    assert e.decide(["employee"], "tool.invoke", "t_delete").allowed


def test_destructive_without_any_approval_policy_fails_closed() -> None:
    e = PolicyEngine(doc(rules=[{"id": "a", "roles": ["x"], "actions": ["tool.invoke"]}]))
    d = e.decide(["x"], "tool.invoke", "anything", risk="destructive")
    assert not d.allowed and "approval" in d.reason
    # a non-destructive call under the same rule is fine
    assert e.decide(["x"], "tool.invoke", "anything", risk="write").allowed


def test_destructive_uses_default_approval_when_rule_has_none() -> None:
    e = PolicyEngine(
        doc(
            default_approval={"approver_roles": ["boss"]},
            rules=[{"id": "a", "roles": ["x"], "actions": ["tool.invoke"]}],
        )
    )
    d = e.decide(["x"], "tool.invoke", "anything", risk="destructive")
    assert d.allowed and d.requires_approval and d.approval is not None
    assert d.approval.approver_roles == ["boss"]


def test_document_validation_rejects_bad_policies() -> None:
    with pytest.raises(ValidationError):
        doc(rules=[{"id": "a", "roles": ["*"], "actions": ["chat"]}])  # wildcard role
    with pytest.raises(ValidationError):
        doc(
            rules=[
                {"id": "a", "roles": ["x"], "actions": ["chat"]},
                {"id": "a", "roles": ["y"], "actions": ["chat"]},
            ]
        )  # duplicate ids
    with pytest.raises(ValidationError):
        doc(role_inheritance={"a": ["b"], "b": ["a"]})  # cycle
    with pytest.raises(ValidationError):
        doc(
            rules=[
                {
                    "id": "a",
                    "effect": "deny",
                    "roles": ["x"],
                    "actions": ["chat"],
                    "approval": {"approver_roles": ["y"]},
                }
            ]
        )
    with pytest.raises(ValidationError):
        doc(rules=[{"id": "a", "roles": [], "actions": ["chat"]}])
    with pytest.raises(ValidationError):
        doc(
            rules=[
                {"id": "a", "roles": ["x"], "actions": ["chat"], "approval": {"approver_roles": []}}
            ]
        )


def test_wildcards_match_whole_names_only(engine: PolicyEngine) -> None:
    # "tickets_get" must not match by prefix/substring tricks
    for resource in ["tickets_get2", "xtickets_get", "tickets_get ", "TICKETS_GET", ""]:
        assert not engine.decide(E, "tool.invoke", resource, risk="read").allowed
