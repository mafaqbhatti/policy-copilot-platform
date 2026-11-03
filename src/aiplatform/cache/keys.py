"""Exact-cache key derivation.

The key covers everything that can change the answer or who may see it: tenant, the caller's
role set (never share across access levels), model, prompt version hash, corpus version, the
retrieved chunk ids, the conversation so far, and the sampling parameters. Key material is
hashed; no message text is stored in a key.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence

from aiplatform.gateway.types import ChatParams, Message

_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_WS = re.compile(r"\s+")


def tenant_token(tenant_id: str) -> str:
    return (
        tenant_id if _SAFE.match(tenant_id) else hashlib.sha256(tenant_id.encode()).hexdigest()[:24]
    )


def roles_digest(roles: Iterable[str]) -> str:
    return hashlib.sha256("\x1f".join(sorted(set(roles))).encode()).hexdigest()[:16]


def scope_digest(*, model: str, prompt_hash: str, corpus_version: int, roles: Iterable[str]) -> str:
    raw = json.dumps([model, prompt_hash, corpus_version, roles_digest(roles)])
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def normalise_text(text: str) -> str:
    return _WS.sub(" ", text).strip()


def exact_key(
    *,
    tenant_id: str,
    roles: Iterable[str],
    messages: Sequence[Message],
    params: ChatParams,
    prompt_hash: str,
    corpus_version: int,
    chunk_ids: Sequence[str],
) -> str:
    payload = {
        "roles": roles_digest(roles),
        "model": params.model,
        "temperature": params.temperature,
        "max_tokens": params.max_tokens,
        "prompt": prompt_hash,
        "corpus": corpus_version,
        "chunks": list(chunk_ids),
        "messages": [[m.role, normalise_text(m.content)] for m in messages],
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return f"exact:{tenant_token(tenant_id)}:{digest}"
