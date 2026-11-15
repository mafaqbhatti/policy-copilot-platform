"""Tests for scripts/seed_supabase_demo.py idempotent persona provisioning."""

from __future__ import annotations

import json

import httpx
import pytest
from scripts.seed_supabase_demo import DEMO_PERSONAS, main, seed_supabase_demo


def test_seed_supabase_demo_is_idempotent_across_two_runs() -> None:
    users: dict[str, dict[str, object]] = {}
    profiles: dict[str, dict[str, object]] = {}
    seq = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seq
        assert request.headers["apikey"] == "srv-key"
        assert request.headers["authorization"] == "Bearer srv-key"

        if request.method == "GET" and request.url.path == "/auth/v1/admin/users":
            return httpx.Response(200, json={"users": list(users.values())})

        if request.method == "POST" and request.url.path == "/auth/v1/admin/users":
            seq += 1
            body = json.loads(request.content.decode())
            uid = f"00000000-0000-4000-8000-{seq:012d}"
            users[uid] = {"id": uid, "email": body["email"]}
            return httpx.Response(200, json=users[uid])

        if request.method == "PUT" and request.url.path.startswith("/auth/v1/admin/users/"):
            uid = request.url.path.rsplit("/", 1)[-1]
            assert uid in users
            return httpx.Response(200, json=users[uid])

        if request.method == "POST" and request.url.path == "/rest/v1/profiles":
            rows = json.loads(request.content.decode())
            for row in rows:
                profiles[row["user_id"]] = row
            return httpx.Response(201)

        raise AssertionError(f"unexpected request {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = seed_supabase_demo(
            "https://demo.supabase.co",
            "srv-key",
            "demo-pass-123",
            probe_password="probe-pass-456",
            client=client,
        )
        assert first.created == len(DEMO_PERSONAS) == 5
        assert first.updated == 0
        assert first.profiles_upserted == 5

        second = seed_supabase_demo(
            "https://demo.supabase.co",
            "srv-key",
            "demo-pass-123",
            probe_password="probe-pass-456",
            client=client,
        )
        assert second.created == 0
        assert second.updated == 5
        assert second.profiles_upserted == 5

    assert len(profiles) == 5
    probe_rows = [p for p in profiles.values() if p["is_probe"] is True]
    assert len(probe_rows) == 1
    assert probe_rows[0]["roles"] == ["employee"]


def test_seed_supabase_demo_cli_requires_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("DEMO_USER_PASSWORD", raising=False)
    assert main([]) == 2
