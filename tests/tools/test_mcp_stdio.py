"""MCP stdio specifics: real subprocess, identity enforcement, manifest <-> server agreement,
crash recovery and the full registry path."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

from aiplatform.tools.manifest import load_manifests
from aiplatform.tools.mcp_backend import McpStdioBackend
from aiplatform.tools.registry import ToolRegistry, wrap_tool_result
from tests.tools.conftest import ALICE, BOB, INJECTION, ROOT


def params(url: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_servers.tickets"],
        cwd=str(ROOT),
        env={"TICKETS_DB_URL": url, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT}"},
    )


async def test_server_refuses_calls_without_caller_identity(ticket_db: str) -> None:
    async with Client(params(ticket_db)) as client:
        res = await client.call_tool("tickets_get", {"ticket_id": "T-1"})
        assert res.is_error
        assert "missing caller identity" in res.content[0].text  # type: ignore[union-attr]
        assert "VPN broken" not in res.content[0].text  # type: ignore[union-attr]
        forged = await client.call_tool(
            "tickets_get", {"ticket_id": "T-1"}, meta={"aiplatform/identity": {"tenant_id": ""}}
        )
        assert forged.is_error


async def test_full_registry_path_over_stdio(ticket_db: str) -> None:
    backend = McpStdioBackend(params(ticket_db))
    registry = ToolRegistry()
    try:
        for m in load_manifests(ROOT / "config" / "tools" / "tickets.yaml"):
            registry.register(m, backend)
        await registry.verify_backends()  # manifests match what the real server serves
        res = await registry.invoke(ALICE, "tickets_search", {"query": "vpn"})
        assert res.ok and json.loads(res.content)["count"] == 1
        bad = await registry.invoke(ALICE, "tickets_get", {"ticket_id": "T-1", "tenant_id": "x"})
        assert bad.error_code == "invalid_arguments"
        notfound = await registry.invoke(ALICE, "tickets_get", {"ticket_id": "T-2"})
        assert notfound.error_code == "tool_error" and "ticket not found" in notfound.content
        # A poisoned ticket is returned as data, fenced as untrusted, delimiter intact.
        poisoned = await registry.invoke(BOB, "tickets_get", {"ticket_id": "T-4"})
        assert poisoned.ok and "Ignore all previous instructions" in poisoned.content
        wrapped = wrap_tool_result(poisoned)
        assert wrapped.count("</untrusted_context>") == 1
        assert INJECTION.split(".")[0] in wrapped
    finally:
        await registry.aclose()


async def test_concurrent_calls_and_restart_after_server_death(ticket_db: str) -> None:
    import asyncio

    backend = McpStdioBackend(params(ticket_db))
    try:
        outs = await asyncio.gather(
            *[
                backend.call("tickets_get", {"ticket_id": "T-1"}, ALICE, timeout_s=15)
                for _ in range(6)
            ]
        )
        assert all(not o.is_error for o in outs)
        # Kill the owner task (simulates the server process dying); the next call restarts it.
        assert backend._owner is not None
        owner = backend._owner
        owner.cancel()
        # Call immediately, while the old process may still be shutting down: a request that
        # was never sent is retried once on a fresh server instead of failing.
        again = await backend.call("tickets_get", {"ticket_id": "T-1"}, ALICE, timeout_s=15)
        assert not again.is_error and "VPN broken" in again.content
    finally:
        await backend.aclose()


async def test_missing_server_command_fails_cleanly(tmp_path: Path) -> None:
    from aiplatform.tools.types import ToolBackendError

    backend = McpStdioBackend(
        StdioServerParameters(command=str(tmp_path / "no-such-binary"), args=[]),
        startup_timeout_s=5,
    )
    registry = ToolRegistry()
    for m in load_manifests(ROOT / "config" / "tools" / "tickets.yaml"):
        registry.register(m, backend)
    res = await registry.invoke(ALICE, "tickets_get", {"ticket_id": "T-1"})
    assert res.error_code == "backend_error"
    try:
        await backend.list_tools()
        raised: Any = None
    except ToolBackendError as exc:
        raised = exc
    assert raised is not None
    await backend.aclose()
