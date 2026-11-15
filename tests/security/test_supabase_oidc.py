"""Supabase-shaped OIDC JWT verification tests (locally generated ES256/RS256 keys).

Note: live Supabase Auth token issuance and custom_access_token_hook execution are UNVERIFIED
until run against a real Supabase project (see docs/LIVE_VERIFICATION.md).
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from aiplatform.api.app import create_app
from aiplatform.auth.jwks import JwksCache
from aiplatform.auth.oidc import OidcAuthenticator, TokenRejectedError
from aiplatform.config import Settings
from aiplatform.gateway import FakeLLMProvider

ROOT = Path(__file__).resolve().parents[2]
SUPABASE_ISS = "https://demo-project.supabase.co/auth/v1"
SUPABASE_AUD = "authenticated"


class _StaticJwks:
    def __init__(self, doc: dict[str, Any]) -> None:
        self._doc = doc

    def fetch(self) -> dict[str, Any]:
        return self._doc


def _make_es256_idp() -> tuple[Any, _StaticJwks]:
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    jwks = {"keys": [{**jwk, "kid": "sb-es256-1", "use": "sig", "alg": "ES256"}]}
    return priv, _StaticJwks(jwks)


def _make_rs256_idp() -> tuple[Any, _StaticJwks]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    jwks = {"keys": [{**jwk, "kid": "sb-rs256-1", "use": "sig", "alg": "RS256"}]}
    return priv, _StaticJwks(jwks)


def _supabase_claims(
    *,
    tenant_id: str | None = "acme",
    roles: list[str] | None = None,
    is_probe: bool = False,
    include_top_level: bool = True,
    aud: str = SUPABASE_AUD,
    iss: str = SUPABASE_ISS,
) -> dict[str, Any]:
    now = int(time.time())
    app_metadata: dict[str, Any] = {"provider": "email", "providers": ["email"]}
    if tenant_id is not None:
        app_metadata["tenant_id"] = tenant_id
    if roles is not None:
        app_metadata["roles"] = roles
    app_metadata["is_probe"] = is_probe

    claims: dict[str, Any] = {
        "iss": iss,
        "sub": str(uuid.uuid4()),
        "aud": aud,
        "exp": now + 3600,
        "iat": now,
        "role": "authenticated",
        "email": "alice.demo@example.com",
        "app_metadata": app_metadata,
        "user_metadata": {"tenant_id": "tampered", "roles": ["tenant-admin"]},
    }
    if include_top_level and tenant_id is not None:
        claims["tenant_id"] = tenant_id
    if include_top_level and roles is not None:
        claims["roles"] = roles
    if include_top_level:
        claims["is_probe"] = is_probe
    return claims


def test_supabase_es256_token_with_dotted_app_metadata_claims_accepted() -> None:
    priv, jwks = _make_es256_idp()
    auth = OidcAuthenticator(
        JwksCache(jwks),
        issuer=SUPABASE_ISS,
        audience=SUPABASE_AUD,
        algorithms=("ES256", "RS256"),
        tenant_claim="app_metadata.tenant_id",
        roles_claim="app_metadata.roles",
        probe_claim="app_metadata.is_probe",
    )
    claims = _supabase_claims(
        tenant_id="acme", roles=["employee", "it-agent"], is_probe=False, include_top_level=False
    )
    token = jwt.encode(claims, priv, algorithm="ES256", headers={"kid": "sb-es256-1"})

    ctx = auth.context_from_claims(auth.verify(token), "trace-1")
    assert ctx.tenant_id == "acme"
    assert ctx.user_id == claims["sub"]
    assert ctx.roles == frozenset({"employee", "it-agent"})
    assert ctx.is_probe is False
    # user_metadata tampering never grants tenant-admin or alters tenant_id
    assert "tenant-admin" not in ctx.roles


def test_supabase_rs256_probe_token_sets_is_probe_from_signed_jwt() -> None:
    priv, jwks = _make_rs256_idp()
    auth = OidcAuthenticator(
        JwksCache(jwks),
        issuer=SUPABASE_ISS,
        audience=SUPABASE_AUD,
        algorithms=("ES256", "RS256"),
        tenant_claim="app_metadata.tenant_id",
        roles_claim="app_metadata.roles",
        probe_claim="app_metadata.is_probe",
    )
    claims = _supabase_claims(tenant_id="acme", roles=["employee"], is_probe=True)
    token = jwt.encode(claims, priv, algorithm="RS256", headers={"kid": "sb-rs256-1"})

    ctx = auth.context_from_claims(auth.verify(token), "trace-probe")
    assert ctx.is_probe is True
    assert ctx.roles == frozenset({"employee"})


def test_supabase_hs256_legacy_token_is_rejected() -> None:
    _, jwks = _make_es256_idp()
    auth = OidcAuthenticator(
        JwksCache(jwks),
        issuer=SUPABASE_ISS,
        audience=SUPABASE_AUD,
        algorithms=("ES256", "RS256"),
        tenant_claim="app_metadata.tenant_id",
        roles_claim="app_metadata.roles",
    )
    token = jwt.encode(
        _supabase_claims(roles=["employee"]),
        "legacy-supabase-jwt-secret-should-fail",
        algorithm="HS256",
        headers={"kid": "sb-es256-1"},
    )
    with pytest.raises(TokenRejectedError, match="algorithm_not_allowed"):
        auth.verify(token)


def test_supabase_user_without_profile_claims_fails_closed() -> None:
    priv, jwks = _make_es256_idp()
    auth = OidcAuthenticator(
        JwksCache(jwks),
        issuer=SUPABASE_ISS,
        audience=SUPABASE_AUD,
        algorithms=("ES256", "RS256"),
        tenant_claim="app_metadata.tenant_id",
        roles_claim="app_metadata.roles",
    )
    claims = _supabase_claims(tenant_id=None, roles=None, include_top_level=False)
    token = jwt.encode(claims, priv, algorithm="ES256", headers={"kid": "sb-es256-1"})
    verified = auth.verify(token)
    with pytest.raises(TokenRejectedError, match="tenant_claim"):
        auth.context_from_claims(verified, "trace-missing")


def test_supabase_bearer_token_end_to_end_through_fastapi() -> None:
    priv, jwks = _make_es256_idp()
    auth = OidcAuthenticator(
        JwksCache(jwks),
        issuer=SUPABASE_ISS,
        audience=SUPABASE_AUD,
        algorithms=("ES256", "RS256"),
        tenant_claim="app_metadata.tenant_id",
        roles_claim="app_metadata.roles",
        probe_claim="app_metadata.is_probe",
    )
    app = create_app(
        Settings(env="test", prompts_dir=ROOT / "prompts"),
        llm=FakeLLMProvider(),
        authenticator=auth,
    )
    client = TestClient(app)
    token = jwt.encode(
        _supabase_claims(tenant_id="acme", roles=["employee"]),
        priv,
        algorithm="ES256",
        headers={"kid": "sb-es256-1"},
    )
    ok = client.post(
        "/v1/chat",
        json={"message": "hello"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok.status_code == 200

    # Wrong audience rejected with 401
    bad_aud = jwt.encode(
        _supabase_claims(tenant_id="acme", roles=["employee"], aud="anon"),
        priv,
        algorithm="ES256",
        headers={"kid": "sb-es256-1"},
    )
    denied = client.post(
        "/v1/chat",
        json={"message": "hello"},
        headers={"Authorization": f"Bearer {bad_aud}"},
    )
    assert denied.status_code == 401


def test_migration_0002_auth_hook_security_properties() -> None:
    sql = (ROOT / "supabase" / "migrations" / "0002_auth_hook.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS public.profiles" in sql
    assert "ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;" in sql
    assert "ALTER TABLE public.profiles FORCE ROW LEVEL SECURITY;" in sql
    assert "REVOKE ALL PRIVILEGES ON TABLE public.profiles FROM anon;" in sql
    assert "REVOKE ALL PRIVILEGES ON TABLE public.profiles FROM authenticated;" in sql
    assert "CREATE OR REPLACE FUNCTION public.custom_access_token_hook" in sql
    assert "SECURITY DEFINER" in sql
    assert "SET search_path = public" in sql
    assert (
        "GRANT EXECUTE ON FUNCTION public.custom_access_token_hook(JSONB) TO supabase_auth_admin"
        in sql
    )
    assert "REVOKE ALL ON FUNCTION public.custom_access_token_hook(JSONB) FROM PUBLIC" in sql
