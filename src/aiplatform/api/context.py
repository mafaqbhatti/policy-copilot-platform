"""Request context: tenant, user, roles, trace id (filled by authentication in layer 07).

Milestone 0 provides a DEV-ONLY header authenticator. It refuses to run when env='prod'.
Milestone 4 replaces it with OIDC JWT validation behind the same `Authenticator` interface.
"""

from __future__ import annotations

import re
import uuid
from typing import Protocol

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class RequestContext(BaseModel):
    tenant_id: str
    user_id: str
    roles: frozenset[str] = Field(default_factory=frozenset)
    trace_id: str
    is_probe: bool = False


class Authenticator(Protocol):
    def authenticate(self, request: Request) -> RequestContext: ...


class DevHeaderAuthenticator:
    """DEV ONLY: trusts X-Tenant-Id / X-User-Id / X-Roles headers. Never use in production."""

    def __init__(self, *, env: str) -> None:
        if env == "prod":
            raise RuntimeError("DevHeaderAuthenticator must not be used when env='prod'")

    def authenticate(self, request: Request) -> RequestContext:
        tenant = request.headers.get("x-tenant-id", "")
        user = request.headers.get("x-user-id", "")
        if not _ID.match(tenant) or not _ID.match(user):
            raise HTTPException(status_code=401, detail="missing or invalid identity headers")
        roles = frozenset(r for r in request.headers.get("x-roles", "").split(",") if _ID.match(r))
        supplied = request.headers.get("x-request-id", "")
        return RequestContext(
            tenant_id=tenant,
            user_id=user,
            roles=roles,
            trace_id=supplied if _ID.match(supplied) else uuid.uuid4().hex,
            is_probe="probe" in roles,
        )


class RejectAllAuthenticator:
    """Used in prod until an OIDC authenticator is configured: fail closed."""

    def authenticate(self, request: Request) -> RequestContext:
        raise HTTPException(status_code=401, detail="authentication not configured")


def current_context(request: Request) -> RequestContext:
    authenticator: Authenticator = request.app.state.authenticator
    return authenticator.authenticate(request)
