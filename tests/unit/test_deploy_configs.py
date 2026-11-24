"""Validation tests for Render, Vercel, and GitHub Actions deployment manifests."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_render_yaml_valid_and_safe() -> None:
    data = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))
    services = data["services"]
    assert len(services) == 1
    svc = services[0]
    assert svc["runtime"] == "python"
    assert svc["autoDeploy"] is False
    assert svc["healthCheckPath"] == "/healthz"
    assert "uv sync --frozen" in svc["buildCommand"]
    assert "--proxy-headers" in svc["startCommand"]
    assert "$PORT" in svc["startCommand"]

    env_map = {e["key"]: e for e in svc["envVars"]}
    assert env_map["PYTHON_VERSION"]["value"].startswith("3.12")
    assert env_map["AIPLATFORM_ENV"]["value"] == "prod"
    assert env_map["AIPLATFORM_DB_POOLER_MODE"]["value"] == "transaction"
    assert env_map["AIPLATFORM_DB_SSLMODE"]["value"] == "require"
    assert env_map["AIPLATFORM_QUOTA_STORE"]["value"] == "sql"
    assert env_map["AIPLATFORM_USAGE_STORE"]["value"] == "sql"
    # Secrets must never have literal values in render.yaml
    for secret_key in ("AIPLATFORM_DB_URL", "AIPLATFORM_METRICS_TOKEN"):
        assert env_map[secret_key].get("sync") is False
        assert "value" not in env_map[secret_key]
    assert "SUPABASE_SERVICE_ROLE_KEY" not in env_map


def test_vercel_json_valid_spa_rewrite_and_csp() -> None:
    data = json.loads((ROOT / "web" / "vercel.json").read_text(encoding="utf-8"))
    assert data["rewrites"] == [{"source": "/(.*)", "destination": "/index.html"}]
    hdrs = {h["key"].lower(): h["value"] for h in data["headers"][0]["headers"]}
    assert hdrs["x-content-type-options"] == "nosniff"
    assert hdrs["x-frame-options"] == "DENY"
    csp = hdrs["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "connect-src" in csp
    assert "supabase.co" in csp
    assert "onrender.com" in csp


def test_github_workflows_parse_cleanly() -> None:
    wf_dir = ROOT / ".github" / "workflows"
    expected = {"ci.yml", "deploy.yml", "keepwarm.yml", "probe.yml"}
    actual = {p.name for p in wf_dir.glob("*.yml")}
    assert expected <= actual
    for name in expected:
        parsed = yaml.safe_load((wf_dir / name).read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)
        assert "jobs" in parsed and len(parsed["jobs"]) >= 1
