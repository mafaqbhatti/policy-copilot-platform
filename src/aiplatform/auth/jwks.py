"""JWKS retrieval and caching with key rotation support.

Behaviour:
- keys are cached for `ttl_s`; an unknown `kid` triggers one refresh, but no more often than
  every `min_refresh_s` (so garbage tokens cannot make us hammer the identity provider);
- if a refresh fails, the stale cache is used for up to `max_stale_s`, then lookups fail closed;
- keys marked `use: enc` are ignored, and a key's `alg` (when present) must match the token's.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx
import jwt
from jwt import PyJWK

from aiplatform.observability.logging import get_logger

log = get_logger("auth.jwks")


class JwksUnavailableError(Exception):
    """The key set cannot be fetched and no usable cached copy exists."""


class UnknownKeyError(Exception):
    """No key with the token's kid in the (refreshed) key set."""


class JwksFetcher(Protocol):
    def fetch(self) -> dict[str, Any]: ...


class HttpJwksFetcher:
    def __init__(
        self, url: str, *, timeout_s: float = 5.0, client: httpx.Client | None = None
    ) -> None:
        self._url = url
        self._timeout_s = timeout_s
        self._client = client

    def fetch(self) -> dict[str, Any]:
        client = self._client or httpx.Client(timeout=self._timeout_s)
        try:
            resp = client.get(self._url, timeout=self._timeout_s)
            resp.raise_for_status()
            data = resp.json()
        finally:
            if self._client is None:
                client.close()
        if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
            raise ValueError("malformed JWKS document")
        return data


class JwksCache:
    def __init__(
        self,
        fetcher: JwksFetcher,
        *,
        ttl_s: float = 600,
        min_refresh_s: float = 30,
        max_stale_s: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher
        self._ttl_s = ttl_s
        self._min_refresh_s = min_refresh_s
        self._max_stale_s = max_stale_s
        self._clock = clock
        self._keys: dict[str, tuple[PyJWK, str | None]] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        now = self._clock()
        self._attempted_at = now
        try:
            doc = self._fetcher.fetch()
        except Exception as exc:
            log.warning("jwks fetch failed", extra={"error": type(exc).__name__})
            return
        keys: dict[str, tuple[PyJWK, str | None]] = {}
        for raw in doc["keys"]:
            if not isinstance(raw, dict) or raw.get("use", "sig") != "sig":
                continue
            kid = raw.get("kid")
            if not isinstance(kid, str) or not kid:
                continue
            try:
                declared = raw.get("alg")
                keys[kid] = (PyJWK(raw), declared if isinstance(declared, str) else None)
            except (jwt.PyJWTError, ValueError, KeyError):
                continue  # one unusable key must not break the others
        self._keys = keys
        self._fetched_at = now

    def get_key(self, kid: str, alg: str) -> Any:
        with self._lock:
            now = self._clock()
            age = None if self._fetched_at is None else now - self._fetched_at
            can_try = self._attempted_at is None or now - self._attempted_at >= self._min_refresh_s
            if (age is None or age >= self._ttl_s or kid not in self._keys) and can_try:
                self._refresh()
                age = None if self._fetched_at is None else self._clock() - self._fetched_at
            if age is None or age > self._max_stale_s:
                raise JwksUnavailableError("no usable key set")
            entry = self._keys.get(kid)
            if entry is None:
                raise UnknownKeyError(kid)
            jwk, declared = entry
            if declared is not None and declared != alg:
                raise UnknownKeyError(kid)
            return jwk.key
