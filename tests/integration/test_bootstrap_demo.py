"""`build_app` from settings alone + the demo provider: the README quickstart, as a test."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from aiplatform.bootstrap import build_app
from aiplatform.cli import main, seed_demo
from aiplatform.config import Settings

ROOT = Path(__file__).resolve().parents[2]


def who(user: str, roles: str, tenant: str = "acme") -> dict[str, str]:
    return {"x-tenant-id": tenant, "x-user-id": user, "x-roles": roles}


def settings_for(tmp_path: Path) -> Settings:
    return Settings(
        env="dev",
        llm_provider="demo",
        db_url=f"sqlite:///{tmp_path / 'demo.sqlite3'}",
        prompts_dir=ROOT / "prompts",
        policy_path=ROOT / "config" / "policy.yaml",
        guardrails_path=ROOT / "config" / "guardrails.yaml",
        tools_manifest_path=ROOT / "config" / "tools" / "tickets.yaml",
        ingest_root=ROOT / "evals" / "corpus",
        memory_enabled=False,
    )


def http(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_seed_then_ask_then_close_a_ticket_with_approval(tmp_path: Path) -> None:
    settings = settings_for(tmp_path)
    await seed_demo(settings, ROOT / "evals" / "corpus")
    await seed_demo(settings, ROOT / "evals" / "corpus")  # idempotent: second run changes nothing
    app = build_app(settings)
    async with http(app) as c:
        assert (await c.get("/readyz")).status_code == 200
        r = await c.post(
            "/v1/chat",
            json={"message": "How many days of annual leave do I get?"},
            headers=who("alice", "employee"),
        )
        body = r.json()
        assert r.status_code == 200 and "25 days" in body["message"] and body["citations"]
        secret = await c.post(
            "/v1/chat",
            json={"message": "What are the executive compensation bands?"},
            headers=who("alice", "employee"),
        )
        assert "don't know" in secret.json()["message"]
        shown = await c.post(
            "/v1/agent/runs", json={"message": "Show ticket T-1"}, headers=who("alice", "employee")
        )
        assert shown.json()["state"] == "completed" and "VPN" in shown.json()["message"]
        close = await c.post(
            "/v1/agent/runs", json={"message": "Close ticket T-3"}, headers=who("alice", "employee")
        )
        assert close.json()["state"] == "awaiting_approval"
        approval = close.json()["approval"]
        done = await c.post(
            f"/v1/approvals/{approval['approval_id']}/decision",
            json={"decision": "approve", "args_hash": approval["args_hash"]},
            headers=who("ivan", "it-agent"),
        )
        assert done.status_code == 200, done.text
        assert done.json()["state"] == "completed"


def test_cli_reports_a_bad_folder_without_a_traceback(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    from aiplatform.config import settings as settings_module

    monkeypatch.setenv("AIPLATFORM_DB_URL", f"sqlite:///{tmp_path / 'x.sqlite3'}")
    settings_module.get_settings.cache_clear()
    try:
        code = main(["ingest", str(tmp_path / "missing"), "--tenant", "acme"])
    finally:
        settings_module.get_settings.cache_clear()
    assert code == 2
    assert "error:" in capsys.readouterr().err
