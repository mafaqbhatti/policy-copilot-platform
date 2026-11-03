"""Tool registry and invocation gate (layer 06).

Order of checks for every call, each failing closed with a typed error:
unknown tool -> risk allowed? -> caller role -> argument schema -> backend call under a timeout
-> output size limit. Tool output is untrusted data: callers must pass it through
`ToolResult` -> `wrap_tool_result` before it reaches the model.

Authorization (policy engine, approvals) happens in the agent executor before this gate. As a
last line of defence the registry itself refuses a destructive tool unless it is handed an
`ApprovalProof` matching the exact tool, tenant, caller and arguments. `allowed_risks` defaults
to read-only; the application enables write and destructive risks explicitly.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from typing import Any

from jsonschema import Draft202012Validator

from aiplatform.gateway.types import ToolSpec
from aiplatform.observability.logging import get_logger
from aiplatform.prompts.composer import wrap_untrusted
from aiplatform.tools.types import (
    ApprovalProof,
    ErrorCode,
    Risk,
    ToolBackend,
    ToolBackendError,
    ToolIdentity,
    ToolManifest,
    ToolOutput,
    ToolResult,
    canonical_args_hash,
)

log = get_logger("tools")

MAX_ARGUMENT_CHARS = 10_000
TRUNCATION_MARK = "\n[output truncated]"


class RegistryError(Exception):
    pass


def wrap_tool_result(result: ToolResult) -> str:
    """The only sanctioned way to show tool output to the model: delimited as untrusted."""
    body = result.content if result.ok else json.dumps({"error": result.error_code})
    return wrap_untrusted("tool_result", body, source=result.tool)


class ToolRegistry:
    def __init__(
        self,
        *,
        allowed_risks: Iterable[Risk] = ("read",),
        read_retries: int = 1,
        retry_delay_s: float = 0.2,
    ) -> None:
        # Only `read` tools are retried (extra attempts after a timeout or backend error). A write
        # or destructive call is never repeated automatically: this protocol carries no
        # idempotency key, so a retry could do the action twice (layer 11).
        self._read_retries = max(0, read_retries)
        self._retry_delay_s = retry_delay_s
        self._manifests: dict[str, ToolManifest] = {}
        self._backends: dict[str, ToolBackend] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        self.allowed_risks: frozenset[Risk] = frozenset(allowed_risks)

    # ---- registration ------------------------------------------------------------
    def register(self, manifest: ToolManifest, backend: ToolBackend) -> None:
        if manifest.name in self._manifests:
            raise RegistryError(f"tool {manifest.name!r} is already registered")
        Draft202012Validator.check_schema(manifest.input_schema)
        self._manifests[manifest.name] = manifest
        self._backends[manifest.name] = backend
        self._validators[manifest.name] = Draft202012Validator(manifest.input_schema)

    async def verify_backends(self) -> None:
        """Fail at startup if a registered tool is not actually served by its backend."""
        for name, backend in self._backends.items():
            served = set(await backend.list_tools())
            if name not in served:
                raise RegistryError(f"backend does not serve registered tool {name!r}")

    def manifest(self, name: str) -> ToolManifest | None:
        return self._manifests.get(name)

    def specs(self, identity: ToolIdentity) -> list[ToolSpec]:
        """Tools to offer the model for this caller: allowed risk and role only."""
        return [
            ToolSpec(name=m.name, description=m.description, parameters=m.input_schema)
            for m in self._manifests.values()
            if m.risk in self.allowed_risks and self._role_ok(m, identity)
        ]

    @staticmethod
    def _role_ok(m: ToolManifest, identity: ToolIdentity) -> bool:
        return not m.required_roles or bool(m.required_roles & identity.roles)

    def check_arguments(self, name: str, arguments: dict[str, Any]) -> bool:
        """True if `arguments` satisfy the tool's schema and size limit (no side effects)."""
        validator = self._validators.get(name)
        if validator is None or len(json.dumps(arguments, default=str)) > MAX_ARGUMENT_CHARS:
            return False
        return not any(True for _ in validator.iter_errors(arguments))

    # ---- invocation --------------------------------------------------------------
    async def invoke(
        self,
        identity: ToolIdentity,
        name: str,
        arguments: dict[str, Any],
        *,
        approval: ApprovalProof | None = None,
    ) -> ToolResult:
        manifest = self._manifests.get(name)
        if manifest is None:
            return self._deny(name, "unknown_tool", identity)
        if manifest.risk not in self.allowed_risks:
            return self._deny(name, "forbidden_risk", identity)
        if not self._role_ok(manifest, identity):
            return self._deny(name, "forbidden_role", identity)
        if manifest.risk == "destructive" and not self._proof_ok(
            approval, name, arguments, identity
        ):
            return self._deny(name, "approval_required", identity)
        if len(json.dumps(arguments, default=str)) > MAX_ARGUMENT_CHARS:
            return self._deny(name, "invalid_arguments", identity)
        errors = list(self._validators[name].iter_errors(arguments))
        if errors:
            # Which fields were wrong is useful; the values are not logged (may hold PII).
            log.info(
                "tool arguments rejected",
                extra={"tool": name, "tenant_id": identity.tenant_id, "error_count": len(errors)},
            )
            return ToolResult(ok=False, tool=name, error_code="invalid_arguments")
        backend = self._backends[name]
        attempts = 1 + (self._read_retries if manifest.risk == "read" else 0)
        output: ToolOutput | None = None
        failure: ErrorCode = "backend_error"
        for attempt in range(attempts):
            try:
                output = await asyncio.wait_for(
                    backend.call(name, arguments, identity, timeout_s=manifest.timeout_s),
                    timeout=manifest.timeout_s,
                )
                break
            except TimeoutError:
                failure = "timeout"
            except ToolBackendError:
                failure = "backend_error"
            except Exception:
                log.exception("tool backend crashed", extra={"tool": name})
                failure = "backend_error"
            if attempt + 1 < attempts:
                await asyncio.sleep(self._retry_delay_s)
        if output is None:
            return self._deny(name, failure, identity)
        content = output.content
        truncated = len(content) > manifest.max_output_chars
        if truncated:
            keep = manifest.max_output_chars - len(TRUNCATION_MARK)
            content = content[: max(keep, 0)] + TRUNCATION_MARK
        if output.is_error:
            return ToolResult(
                ok=False, tool=name, content=content, error_code="tool_error", truncated=truncated
            )
        return ToolResult(ok=True, tool=name, content=content, truncated=truncated)

    @staticmethod
    def _proof_ok(
        proof: ApprovalProof | None, name: str, arguments: dict[str, Any], identity: ToolIdentity
    ) -> bool:
        return (
            proof is not None
            and proof.tool == name
            and proof.tenant_id == identity.tenant_id
            and proof.args_hash
            == canonical_args_hash(name, arguments, identity.tenant_id, identity.user_id)
        )

    @staticmethod
    def _deny(name: str, code: Any, identity: ToolIdentity) -> ToolResult:
        log.info(
            "tool call denied",
            extra={"tool": name, "tenant_id": identity.tenant_id, "error_code": code},
        )
        return ToolResult(ok=False, tool=name, error_code=code)

    async def aclose(self) -> None:
        for backend in {id(b): b for b in self._backends.values()}.values():
            await backend.aclose()
