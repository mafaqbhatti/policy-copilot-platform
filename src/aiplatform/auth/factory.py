from __future__ import annotations

from aiplatform.api.context import Authenticator, DevHeaderAuthenticator, RejectAllAuthenticator
from aiplatform.auth.jwks import HttpJwksFetcher, JwksCache
from aiplatform.auth.oidc import OidcAuthenticator
from aiplatform.config import Settings


def build_authenticator(settings: Settings) -> Authenticator:
    if settings.auth_mode == "oidc":
        return OidcAuthenticator(
            JwksCache(
                HttpJwksFetcher(settings.oidc_jwks_url),
                ttl_s=settings.oidc_jwks_ttl_s,
                min_refresh_s=settings.oidc_jwks_min_refresh_s,
                max_stale_s=settings.oidc_jwks_max_stale_s,
            ),
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
            algorithms=settings.oidc_algorithms,
            tenant_claim=settings.oidc_tenant_claim,
            roles_claim=settings.oidc_roles_claim,
            probe_claim=settings.oidc_probe_claim,
            role_map=settings.oidc_role_map,
            leeway_s=settings.oidc_leeway_s,
            max_lifetime_s=settings.oidc_max_token_lifetime_s,
        )
    if settings.env == "prod":
        return RejectAllAuthenticator()
    return DevHeaderAuthenticator(env=settings.env)
