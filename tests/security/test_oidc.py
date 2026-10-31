"""Token validation: every way a token can be wrong must end in a rejection."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI, Request
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from aiplatform.api.context import current_context
from aiplatform.auth.jwks import HttpJwksFetcher, JwksCache
from aiplatform.auth.oidc import OidcAuthenticator
from aiplatform.config import Settings

ISS, AUD = "https://idp.example/realms/acme", "aiplatform"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Idp:
    """A fake identity provider: signing keys, a JWKS document and a fetch counter."""

    def __init__(self) -> None:
        self.keys: dict[str, Any] = {}
        self.fetches = 0
        self.down = False
        self.add_key("k1")

    def add_key(self, kid: str, kind: str = "rsa") -> Any:
        priv = (
            rsa.generate_private_key(public_exponent=65537, key_size=2048)
            if kind == "rsa"
            else ec.generate_private_key(ec.SECP256R1())
        )
        self.keys[kid] = priv
        return priv

    def jwks(self) -> dict[str, Any]:
        out = []
        for kid, priv in self.keys.items():
            algo = RSAAlgorithm if isinstance(priv, rsa.RSAPrivateKey) else ECAlgorithm
            jwk = json.loads(algo.to_jwk(priv.public_key()))
            out.append({**jwk, "kid": kid, "use": "sig"})
        return {"keys": out}

    def fetch(self) -> dict[str, Any]:
        self.fetches += 1
        if self.down:
            raise ConnectionError("idp down")
        return self.jwks()

    def token(self, kid: str = "k1", alg: str = "RS256", **over: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISS,
            "aud": AUD,
            "sub": "alice",
            "iat": now,
            "exp": now + 300,
            "tenant_id": "acme",
            "roles": ["employee", "it-agent", "unknown-role"],
        }
        claims.update(over)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, self.keys[kid], algorithm=alg, headers={"kid": kid})


@pytest.fixture
def idp() -> Idp:
    return Idp()


def make_auth(idp: Idp, clock: Clock | None = None, **kw: Any) -> OidcAuthenticator:
    cache = JwksCache(idp, ttl_s=600, min_refresh_s=30, max_stale_s=3600, clock=clock or Clock())  # type: ignore[arg-type]
    kw.setdefault("role_map", {"employee": "employee", "it-agent": "it-agent"})
    return OidcAuthenticator(cache, issuer=ISS, audience=AUD, **kw)


def client_for(auth: OidcAuthenticator) -> httpx.Client:
    app = FastAPI()
    app.state.authenticator = auth

    @app.get("/whoami")
    def whoami(request: Request) -> dict[str, Any]:
        ctx = current_context(request)
        return {"tenant": ctx.tenant_id, "user": ctx.user_id, "roles": sorted(ctx.roles)}

    from fastapi.testclient import TestClient

    return TestClient(app)


def get(client: httpx.Client, token: str | None, scheme: str = "Bearer") -> httpx.Response:
    headers = {"Authorization": f"{scheme} {token}"} if token is not None else {}
    return client.get("/whoami", headers=headers)


def test_valid_token_yields_context_with_mapped_roles(idp: Idp) -> None:
    c = client_for(make_auth(idp))
    r = get(c, idp.token())
    assert r.status_code == 200
    assert r.json() == {"tenant": "acme", "user": "alice", "roles": ["employee", "it-agent"]}


def test_ec_keys_work_too(idp: Idp) -> None:
    idp.add_key("e1", "ec")
    r = get(client_for(make_auth(idp)), idp.token("e1", "ES256"))
    assert r.status_code == 200


def forged_alg_none(idp: Idp) -> str:
    def b64(d: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    now = int(time.time())
    body = {
        "iss": ISS,
        "aud": AUD,
        "sub": "admin",
        "iat": now,
        "exp": now + 300,
        "tenant_id": "acme",
    }
    return f"{b64({'alg': 'none', 'kid': 'k1'})}.{b64(body)}."


def hs256_with_public_key(idp: Idp) -> str:
    """Classic algorithm confusion: sign with HMAC using the RSA public key as the secret."""
    pub = json.dumps(idp.jwks()["keys"][0]).encode()
    now = int(time.time())
    body = {
        "iss": ISS,
        "aud": AUD,
        "sub": "admin",
        "iat": now,
        "exp": now + 300,
        "tenant_id": "acme",
    }
    import hashlib
    import hmac

    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    head = b64(json.dumps({"alg": "HS256", "kid": "k1", "typ": "JWT"}).encode())
    payload = b64(json.dumps(body).encode())
    sig = hmac.new(pub, f"{head}.{payload}".encode(), hashlib.sha256).digest()
    return f"{head}.{payload}.{b64(sig)}"


def tampered_payload(idp: Idp) -> str:
    h, p, s = idp.token().split(".")
    body = json.loads(base64.urlsafe_b64decode(p + "=="))
    body["tenant_id"] = "globex"
    new = base64.urlsafe_b64encode(json.dumps(body).encode()).rstrip(b"=").decode()
    return f"{h}.{new}.{s}"


@pytest.mark.parametrize(
    "name,make",
    [
        ("expired", lambda i: i.token(exp=int(time.time()) - 3600, iat=int(time.time()) - 7200)),
        ("wrong_audience", lambda i: i.token(aud="someone-else")),
        ("wrong_issuer", lambda i: i.token(iss="https://evil.example")),
        ("missing_sub", lambda i: i.token(sub=None)),
        ("missing_exp", lambda i: i.token(exp=None)),
        ("missing_iat", lambda i: i.token(iat=None)),
        ("missing_tenant", lambda i: i.token(tenant_id=None)),
        ("tenant_not_string", lambda i: i.token(tenant_id=["acme", "globex"])),
        ("tenant_with_injection", lambda i: i.token(tenant_id="acme'; DROP TABLE x;--")),
        ("future_nbf", lambda i: i.token(nbf=int(time.time()) + 3600)),
        (
            "iat_in_future",
            lambda i: i.token(iat=int(time.time()) + 3600, exp=int(time.time()) + 7200),
        ),
        ("lifetime_too_long", lambda i: i.token(exp=int(time.time()) + 10 * 86400)),
        ("alg_none", forged_alg_none),
        ("alg_confusion_hs256", hs256_with_public_key),
        ("tampered_payload", tampered_payload),
        ("garbage", lambda i: "not-a-jwt"),
        ("oversize", lambda i: "a" * 9000),
        (
            "unknown_kid",
            lambda i: jwt.encode(
                {
                    "iss": ISS,
                    "aud": AUD,
                    "sub": "a",
                    "iat": int(time.time()),
                    "exp": int(time.time()) + 60,
                    "tenant_id": "acme",
                },
                i.keys["k1"],
                algorithm="RS256",
                headers={"kid": "nope"},
            ),
        ),
        (
            "no_kid",
            lambda i: jwt.encode(
                {
                    "iss": ISS,
                    "aud": AUD,
                    "sub": "a",
                    "iat": int(time.time()),
                    "exp": int(time.time()) + 60,
                    "tenant_id": "acme",
                },
                i.keys["k1"],
                algorithm="RS256",
            ),
        ),
    ],
)
def test_bad_tokens_are_rejected_with_a_generic_401(
    idp: Idp, name: str, make: Callable[[Idp], str]
) -> None:
    r = get(client_for(make_auth(idp)), make(idp))
    assert r.status_code == 401, name
    assert r.json() == {"detail": "invalid token"}  # the reason is not revealed to the caller
    assert "Bearer" in r.headers["www-authenticate"]


def test_signature_from_another_key_with_a_known_kid_is_rejected(idp: Idp) -> None:
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    tok = jwt.encode(
        {"iss": ISS, "aud": AUD, "sub": "a", "iat": now, "exp": now + 60, "tenant_id": "acme"},
        attacker,
        algorithm="RS256",
        headers={"kid": "k1"},
    )
    assert get(client_for(make_auth(idp)), tok).status_code == 401


def test_missing_or_wrong_scheme_header(idp: Idp) -> None:
    c = client_for(make_auth(idp))
    assert get(c, None).status_code == 401
    assert get(c, idp.token(), scheme="Basic").status_code == 401
    assert get(c, "", scheme="Bearer").status_code == 401


def test_algorithm_allowlist_rejects_unlisted_and_symmetric_config(idp: Idp) -> None:
    with pytest.raises(ValueError):
        make_auth(idp, algorithms=("HS256",))
    with pytest.raises(ValueError):
        make_auth(idp, algorithms=("none",))
    with pytest.raises(ValueError):
        make_auth(idp, algorithms=())
    only_es = make_auth(idp, algorithms=("ES256",))
    assert get(client_for(only_es), idp.token()).status_code == 401  # RS256 not allowed here


def test_unmapped_roles_are_dropped_and_nested_claim_paths_work(idp: Idp) -> None:
    auth = make_auth(idp, roles_claim="realm_access.roles", role_map={"hr": "hr-staff"})
    tok = idp.token(realm_access={"roles": ["hr", "admin", "x y"]}, roles=None)
    r = get(client_for(auth), tok)
    assert r.json()["roles"] == ["hr-staff"]
    none = get(client_for(auth), idp.token(roles=None))
    assert none.json()["roles"] == []


def test_key_rotation_unknown_kid_triggers_one_throttled_refresh(idp: Idp) -> None:
    clock = Clock()
    c = client_for(make_auth(idp, clock))
    assert get(c, idp.token("k1")).status_code == 200
    assert idp.fetches == 1
    idp.add_key("k2")  # the provider rotates in a new signing key
    clock.t += 5  # inside the min-refresh window: a refresh is NOT allowed yet
    assert get(c, idp.token("k2")).status_code == 401
    assert idp.fetches == 1
    clock.t += 60  # window passed: the unknown kid triggers exactly one refresh
    assert get(c, idp.token("k2")).status_code == 200
    assert idp.fetches == 2
    assert get(c, idp.token("k1")).status_code == 200  # old key still served
    assert idp.fetches == 2


def test_garbage_tokens_cannot_make_us_hammer_the_idp(idp: Idp) -> None:
    clock = Clock()
    c = client_for(make_auth(idp, clock))
    get(c, idp.token())
    bogus = jwt.encode({"sub": "x"}, idp.keys["k1"], algorithm="RS256", headers={"kid": "zzz"})
    for _ in range(50):
        get(c, bogus)
    assert idp.fetches <= 2


def test_idp_outage_uses_stale_keys_then_fails_closed(idp: Idp) -> None:
    clock = Clock()
    c = client_for(make_auth(idp, clock))
    assert get(c, idp.token()).status_code == 200
    idp.down = True
    clock.t += 700  # cache expired, refresh fails, stale copy still allowed
    assert get(c, idp.token()).status_code == 200
    clock.t += 4000  # beyond max_stale
    assert get(c, idp.token()).status_code == 503


def test_cold_start_with_idp_down_fails_closed(idp: Idp) -> None:
    idp.down = True
    assert get(client_for(make_auth(idp)), idp.token()).status_code == 503


def test_http_fetcher_parses_and_rejects_malformed_documents(idp: Idp) -> None:
    ok = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=idp.jwks())))
    assert len(HttpJwksFetcher("https://idp/jwks", client=ok).fetch()["keys"]) == 1
    bad = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"x": 1})))
    with pytest.raises(ValueError):
        HttpJwksFetcher("https://idp/jwks", client=bad).fetch()
    err = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(httpx.HTTPStatusError):
        HttpJwksFetcher("https://idp/jwks", client=err).fetch()


def test_settings_enforce_auth_mode_rules() -> None:
    with pytest.raises(ValueError):
        Settings(env="dev", auth_mode="oidc")  # issuer/audience/jwks missing
    with pytest.raises(ValueError):
        Settings(
            env="prod",
            llm_provider="litellm",
            auth_mode="dev_header",
            model_fast="m",
            model_standard="m",
            model_strong="m",
        )
    with pytest.raises(ValueError):
        Settings(
            env="prod",
            auth_mode="oidc",
            oidc_issuer=ISS,
            oidc_audience=AUD,
            oidc_jwks_url="http://idp/jwks",
            llm_provider="litellm",
            model_fast="m",
            model_standard="m",
            model_strong="m",
        )
