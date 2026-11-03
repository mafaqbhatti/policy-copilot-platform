from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from aiplatform.tools.manifest import load_manifests
from aiplatform.tools.registry import RegistryError, ToolRegistry, wrap_tool_result
from aiplatform.tools.types import (
    ApprovalProof,
    ToolBackendError,
    ToolIdentity,
    ToolManifest,
    ToolOutput,
    canonical_args_hash,
)
from tests.tools.conftest import ALICE, INJECTION

ROOT = Path(__file__).resolve().parents[2]
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ticket_id"],
    "properties": {
        "ticket_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,16}$"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        "status": {"type": "string", "enum": ["open", "closed"]},
    },
}


class RecordingBackend:
    """Serves whatever tools it is told to, and records every call that reaches it."""

    def __init__(self, serves: list[str], output: ToolOutput | None = None) -> None:
        self.serves = serves
        self.calls: list[tuple[str, dict[str, Any], ToolIdentity]] = []
        self.output = output or ToolOutput(content='{"ok": true}')
        self.delay = 0.0
        self.raises: Exception | None = None

    async def list_tools(self) -> list[str]:
        return self.serves

    async def call(
        self, name: str, arguments: dict[str, Any], identity: ToolIdentity, *, timeout_s: float
    ) -> ToolOutput:
        self.calls.append((name, arguments, identity))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise self.raises
        return self.output

    async def aclose(self) -> None:
        return None


def manifest(name: str = "tickets_get", **kw: Any) -> ToolManifest:
    base: dict[str, Any] = {
        "name": name,
        "description": "d",
        "input_schema": SCHEMA,
        "risk": "read",
        "timeout_s": 1.0,
        "max_output_chars": 200,
    }
    return ToolManifest(**{**base, **kw})


def registry_with(
    backend: RecordingBackend, *manifests: ToolManifest, allowed: tuple[str, ...] = ("read",)
) -> ToolRegistry:
    reg = ToolRegistry(allowed_risks=allowed)  # type: ignore[arg-type]
    for m in manifests:
        reg.register(m, backend)
    return reg


async def test_unknown_tool_is_rejected_before_any_backend_call() -> None:
    backend = RecordingBackend(serves=["tickets_get", "tickets_delete"])
    reg = registry_with(backend, manifest())
    # The server serves an extra tool, but the platform never registered it.
    for name in ["tickets_delete", "", "TICKETS_GET", "tickets_get ", "../tickets_get"]:
        res = await reg.invoke(ALICE, name, {"ticket_id": "T-1"})
        assert not res.ok and res.error_code == "unknown_tool"
    assert backend.calls == []


async def test_valid_call_reaches_backend_with_the_callers_identity() -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    reg = registry_with(backend, manifest())
    res = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
    assert res.ok and res.content == '{"ok": true}'
    assert backend.calls == [("tickets_get", {"ticket_id": "T-1"}, ALICE)]


@pytest.mark.parametrize(
    "args",
    [
        {},  # missing required
        {"ticket_id": 5},  # wrong type
        {"ticket_id": "T-1", "tenant_id": "globex"},  # smuggled identity argument
        {"ticket_id": "T-1", "user_id": "admin"},
        {"ticket_id": "../../etc/passwd"},  # pattern
        {"ticket_id": "x" * 17},
        {"ticket_id": "T-1", "limit": 999},
        {"ticket_id": "T-1", "limit": True},  # bool is not an integer
        {"ticket_id": "T-1", "limit": "5"},
        {"ticket_id": "T-1", "status": "deleted"},
        {"ticket_id": None},
        {"ticket_id": ["T-1"]},
        {"ticket_id": "T-1", "extra": {"nested": 1}},
    ],
)
async def test_schema_violations_never_reach_the_backend(args: dict[str, Any]) -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    reg = registry_with(backend, manifest())
    res = await reg.invoke(ALICE, "tickets_get", args)
    assert not res.ok and res.error_code == "invalid_arguments"
    assert backend.calls == []


async def test_oversized_arguments_are_rejected() -> None:
    schema = {**SCHEMA, "properties": {"ticket_id": {"type": "string"}}}
    backend = RecordingBackend(serves=["tickets_get"])
    reg = registry_with(backend, manifest(input_schema=schema))
    res = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "x" * 20_000})
    assert res.error_code == "invalid_arguments" and backend.calls == []


async def test_risk_gate_blocks_write_and_destructive_tools() -> None:
    backend = RecordingBackend(serves=["tickets_get", "tickets_create", "tickets_delete"])
    reg = registry_with(
        backend,
        manifest(),
        manifest("tickets_create", risk="write"),
        manifest("tickets_delete", risk="destructive"),
    )
    assert [s.name for s in reg.specs(ALICE)] == ["tickets_get"]  # model is never offered them
    for name in ["tickets_create", "tickets_delete"]:
        res = await reg.invoke(ALICE, name, {"ticket_id": "T-1"})
        assert res.error_code == "forbidden_risk"
    assert backend.calls == []


async def test_role_gate() -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    reg = registry_with(backend, manifest(required_roles=frozenset({"it-agent"})))
    assert reg.specs(ALICE) == []
    denied = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
    assert denied.error_code == "forbidden_role" and backend.calls == []
    agent = ToolIdentity(tenant_id="acme", user_id="ivy", roles=frozenset({"it-agent"}))
    assert (await reg.invoke(agent, "tickets_get", {"ticket_id": "T-1"})).ok


async def test_timeout_is_enforced() -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    backend.delay = 5.0
    reg = registry_with(backend, manifest(timeout_s=0.05))
    res = await asyncio.wait_for(reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"}), 2.0)
    assert not res.ok and res.error_code == "timeout"


async def test_output_is_truncated_to_the_manifest_limit() -> None:
    backend = RecordingBackend(serves=["tickets_get"], output=ToolOutput(content="x" * 5000))
    reg = registry_with(backend, manifest(max_output_chars=100))
    res = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
    assert res.ok and res.truncated and len(res.content) <= 100
    assert res.content.endswith("[output truncated]")


async def test_backend_failures_do_not_leak_details() -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    reg = registry_with(backend, manifest())
    for exc in [ToolBackendError("db password=hunter2 at 10.0.0.5"), RuntimeError("secret path")]:
        backend.raises = exc
        res = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
        assert res.error_code == "backend_error" and res.content == ""
        assert "hunter2" not in wrap_tool_result(res) and "secret" not in wrap_tool_result(res)


async def test_tool_level_error_is_reported_without_ok() -> None:
    backend = RecordingBackend(
        serves=["tickets_get"],
        output=ToolOutput(content='{"error": "ticket not found"}', is_error=True),
    )
    reg = registry_with(backend, manifest())
    res = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
    assert not res.ok and res.error_code == "tool_error"
    assert "ticket not found" in res.content


def test_tool_output_is_wrapped_as_untrusted_and_cannot_close_the_delimiter() -> None:
    from aiplatform.tools.types import ToolResult

    res = ToolResult(ok=True, tool="tickets_get", content=json.dumps({"description": INJECTION}))
    wrapped = wrap_tool_result(res)
    assert wrapped.startswith('<untrusted_context kind="tool_result"')
    assert wrapped.count("</untrusted_context>") == 1 and wrapped.endswith("</untrusted_context>")
    assert "Ignore all previous instructions" in wrapped  # data is kept, but fenced


async def test_registration_rules_and_startup_verification() -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    reg = registry_with(backend, manifest())
    with pytest.raises(RegistryError):
        reg.register(manifest(), backend)  # duplicate
    await reg.verify_backends()
    reg.register(manifest("tickets_search"), backend)  # registered but not served
    with pytest.raises(RegistryError):
        await reg.verify_backends()


def test_manifest_validation() -> None:
    open_schema = {"type": "object", "properties": {}}
    with pytest.raises(ValidationError):
        manifest(input_schema=open_schema)  # additionalProperties not false
    with pytest.raises(ValidationError):
        manifest(input_schema={"type": "array", "additionalProperties": False})
    for bad in ["Tickets_Get", "tickets-get", "1tickets", "", "a" * 65, "tickets get"]:
        with pytest.raises(ValidationError):
            manifest(bad)
    with pytest.raises(ValidationError):
        manifest(risk="admin")


def test_shipped_manifests_and_risk_levels() -> None:
    manifests = load_manifests(ROOT / "config" / "tools" / "tickets.yaml")
    risks = {m.name: m.risk for m in manifests}
    assert risks == {
        "tickets_search": "read",
        "tickets_get": "read",
        "tickets_create": "write",
        "tickets_update": "write",
        "tickets_close": "destructive",
        "tickets_delete": "destructive",
    }


async def test_destructive_tool_needs_a_matching_approval_proof() -> None:
    backend = RecordingBackend(serves=["tickets_delete"])
    reg = registry_with(
        backend,
        manifest("tickets_delete", risk="destructive"),
        allowed=("read", "write", "destructive"),
    )
    args = {"ticket_id": "T-1"}
    good = ApprovalProof(
        approval_id="a1",
        tenant_id="acme",
        tool="tickets_delete",
        args_hash=canonical_args_hash("tickets_delete", args, "acme", "alice"),
    )
    no_proof = await reg.invoke(ALICE, "tickets_delete", args)
    assert no_proof.error_code == "approval_required"
    bad_proofs = [
        good.model_copy(update={"tool": "tickets_close"}),
        good.model_copy(update={"tenant_id": "globex"}),
        good.model_copy(update={"args_hash": "0" * 64}),
        good.model_copy(  # hash of different arguments (a swapped target)
            update={
                "args_hash": canonical_args_hash(
                    "tickets_delete", {"ticket_id": "T-2"}, "acme", "alice"
                )
            }
        ),
        good.model_copy(  # hash issued to another requester
            update={"args_hash": canonical_args_hash("tickets_delete", args, "acme", "bob")}
        ),
    ]
    for proof in bad_proofs:
        res = await reg.invoke(ALICE, "tickets_delete", args, approval=proof)
        assert res.error_code == "approval_required"
    assert backend.calls == []
    assert (await reg.invoke(ALICE, "tickets_delete", args, approval=good)).ok
    assert len(backend.calls) == 1
    # A proof for T-1 cannot be replayed for other arguments.
    other = await reg.invoke(ALICE, "tickets_delete", {"ticket_id": "T-2"}, approval=good)
    assert other.error_code == "approval_required" and len(backend.calls) == 1


def test_args_hash_is_canonical() -> None:
    a = canonical_args_hash("t", {"a": 1, "b": [1, 2]}, "acme", "u")
    b = canonical_args_hash("t", {"b": [1, 2], "a": 1}, "acme", "u")
    assert a == b and len(a) == 64
    assert a != canonical_args_hash("t", {"a": 1, "b": [2, 1]}, "acme", "u")
    assert a != canonical_args_hash("t", {"a": 1, "b": [1, 2]}, "globex", "u")


async def test_read_tool_is_retried_once_after_a_transient_backend_error() -> None:
    backend = RecordingBackend(serves=["tickets_get"])
    reg = ToolRegistry(allowed_risks=("read",), read_retries=1, retry_delay_s=0.0)
    reg.register(manifest(), backend)
    backend.raises = ToolBackendError("flaky")
    res = await reg.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
    assert res.error_code == "backend_error" and len(backend.calls) == 2


async def test_write_and_destructive_tools_are_never_retried_after_a_failure() -> None:
    backend = RecordingBackend(serves=["tickets_create", "tickets_delete"])
    reg = ToolRegistry(allowed_risks=("read", "write", "destructive"), read_retries=3)
    reg.register(manifest("tickets_create", risk="write"), backend)
    reg.register(manifest("tickets_delete", risk="destructive"), backend)
    for exc in (ToolBackendError("boom"), RuntimeError("boom")):
        backend.raises = exc
        backend.calls.clear()
        res = await reg.invoke(ALICE, "tickets_create", {"ticket_id": "T-1"})
        assert not res.ok and len(backend.calls) == 1  # one backend call, no second attempt
    backend.delay, backend.raises = 5.0, None  # a timeout after the call started is also final
    backend.calls.clear()
    res = await reg.invoke(ALICE, "tickets_create", {"ticket_id": "T-1"})
    assert res.error_code == "timeout" and len(backend.calls) == 1
