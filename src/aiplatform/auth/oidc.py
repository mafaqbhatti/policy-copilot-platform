"""OIDC bearer-token authenticator.

Fail-closed rules: only asymmetric algorithms from an allowlist (never `none` or HMAC, which
blocks algorithm-confusion attacks), signature + exp + iat + iss + aud always verified, `sub` and
the tenant claim required, bounded token size and lifetime. A rejected token yields a generic
401; the specific reason is logged as a rule id, never the token itself.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any

import jwt
from fastapi import HTTPException, Request

from aiplatform.api.context import RequestContext
from aiplatform.auth.jwks import JwksCache, JwksUnavailableError, UnknownKeyError
from aiplatform.observability.logging import get_logger

log = get_logger("auth.oidc")

ASYMMETRIC_ALGORITHMS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "PS256", "PS384"})
_TENANT = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_USER = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
_ROLE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MAX_TOKEN_CHARS = 8192


class TokenRejectedError(Exception):
    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


def _dig(claims: Mapping[str, Any], path: str) -> Any:
    cur: Any = claims
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


class OidcAuthenticator:
    def __init__(
        self,
        keys: JwksCache,
        *,
        issuer: str,
        audience: str,
        algorithms: tuple[str, ...] = ("RS256", "ES256"),
        tenant_claim: str = "tenant_id",
        roles_claim: str = "roles",
        probe_claim: str = "is_probe",
        role_map: Mapping[str, str] | None = None,
        leeway_s: int = 30,
        max_lifetime_s: int = 86400,
    ) -> None:
        bad = set(algorithms) - ASYMMETRIC_ALGORITHMS
        if bad or not algorithms:
            raise ValueError(f"unsupported or empty algorithm list: {sorted(bad)}")
        if not issuer or not audience:
            raise ValueError("issuer and audience are required")
        self._keys = keys
        self._issuer = issuer
        self._audience = audience
        self._algorithms = algorithms
        self._tenant_claim = tenant_claim
        self._roles_claim = roles_claim
        self._probe_claim = probe_claim
        self._role_map = dict(role_map) if role_map else None
        self._leeway_s = leeway_s
        self._max_lifetime_s = max_lifetime_s

    # ---- core --------------------------------------------------------------------
    def verify(self, token: str) -> dict[str, Any]:
        if not token or len(token) > MAX_TOKEN_CHARS:
            raise TokenRejectedError("token_size")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise TokenRejectedError("malformed") from exc
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in self._algorithms:
            raise TokenRejectedError("algorithm_not_allowed")
        if not isinstance(kid, str) or not kid or len(kid) > 128:
            raise TokenRejectedError("missing_kid")
        try:
            key = self._keys.get_key(kid, alg)
        except UnknownKeyError as exc:
            raise TokenRejectedError("unknown_key") from exc
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[alg],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway_s,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenRejectedError("expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise TokenRejectedError("audience") from exc
        except jwt.InvalidIssuerError as exc:
            raise TokenRejectedError("issuer") from exc
        except jwt.PyJWTError as exc:
            raise TokenRejectedError("invalid_" + type(exc).__name__.lower()) from exc
        if claims["exp"] - claims["iat"] > self._max_lifetime_s:
            raise TokenRejectedError("lifetime_too_long")
        return dict(claims)

    def context_from_claims(self, claims: Mapping[str, Any], trace_id: str) -> RequestContext:
        tenant = _dig(claims, self._tenant_claim)
        user = claims.get("sub")
        if not isinstance(tenant, str) or not _TENANT.match(tenant):
            raise TokenRejectedError("tenant_claim")
        if not isinstance(user, str) or not _USER.match(user):
            raise TokenRejectedError("subject_claim")
        raw_roles = _dig(claims, self._roles_claim)
        external = (
            [r for r in raw_roles if isinstance(r, str)] if isinstance(raw_roles, list) else []
        )
        roles: set[str] = set()
        for r in external:
            mapped = self._role_map.get(r) if self._role_map is not None else r
            if mapped and _ROLE.match(mapped):
                roles.add(mapped)  # unmapped external roles are dropped (deny by default)
        probe_val = _dig(claims, self._probe_claim)
        is_probe = probe_val is True or "probe" in roles
        return RequestContext(
            tenant_id=tenant,
            user_id=user,
            roles=frozenset(roles),
            trace_id=trace_id,
            is_probe=is_probe,
        )

    # ---- Authenticator interface -------------------------------------------------
    def authenticate(self, request: Request) -> RequestContext:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        challenge = {"WWW-Authenticate": 'Bearer error="invalid_token"'}
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(
                status_code=401,
                detail="missing bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        supplied = request.headers.get("x-request-id", "")
        trace_id = supplied if _TENANT.match(supplied) else uuid.uuid4().hex
        try:
            return self.context_from_claims(self.verify(token.strip()), trace_id)
        except TokenRejectedError as exc:
            log.info("token rejected", extra={"rule_id": exc.rule})
            raise HTTPException(status_code=401, detail="invalid token", headers=challenge) from exc
        except JwksUnavailableError as exc:
            log.warning("identity provider keys unavailable")
            raise HTTPException(
                status_code=503, detail="authentication temporarily unavailable"
            ) from exc
