"""Tests for scripts/check_supabase_security.py Data API lockdown verifier."""

from __future__ import annotations

import httpx
from scripts.check_supabase_security import CHECKED_TABLES, check_data_api_lockdown, main


def test_check_data_api_lockdown_passes_when_all_tables_return_401_or_403() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        assert request.headers["apikey"] == "anon-test-key"
        assert request.headers["authorization"] == "Bearer anon-test-key"
        return httpx.Response(403, json={"message": "permission denied"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_data_api_lockdown(
            "https://demo.supabase.co",
            "anon-test-key",
            client=client,
        )

    assert len(results) == len(CHECKED_TABLES)
    assert all(r.ok for r in results)
    assert len(seen) == len(CHECKED_TABLES) * 2


def test_check_data_api_lockdown_detects_exposed_table() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/documents") and request.method == "GET":
            return httpx.Response(200, json=[{"doc_id": "leaked"}])
        if request.url.path.endswith("/tickets") and request.method == "POST":
            return httpx.Response(201, json=[{"ticket_id": "injected"}])
        return httpx.Response(401, json={"message": "denied"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = check_data_api_lockdown(
            "https://demo.supabase.co",
            "anon-test-key",
            client=client,
        )

    exposed = {r.table for r in results if not r.ok}
    assert exposed == {"documents", "tickets"}


def test_check_supabase_security_cli_requires_url_and_key(monkeypatch: object) -> None:
    import pytest

    mp: pytest.MonkeyPatch = monkeypatch  # type: ignore[assignment]
    mp.delenv("SUPABASE_URL", raising=False)
    mp.delenv("SUPABASE_ANON_KEY", raising=False)
    assert main([]) == 2
