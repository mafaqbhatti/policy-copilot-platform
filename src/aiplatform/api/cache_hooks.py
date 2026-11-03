"""Route-side cache logic (layer 10). One session per request; `None` means "do not cache"."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from aiplatform.api.context import RequestContext
from aiplatform.cache.exact import CachedAnswer, cacheability
from aiplatform.cache.factory import CacheBundle
from aiplatform.cache.keys import exact_key, scope_digest, tenant_token
from aiplatform.gateway.types import ChatParams, LLMResponse, Message, Usage
from aiplatform.observability.logging import get_logger
from aiplatform.retrieval.answer import RagContext

log = get_logger("cache")


class CacheSession:
    def __init__(
        self,
        bundle: CacheBundle,
        ctx: RequestContext,
        key: str,
        scope: str,
        query: str,
        chunk_ids: list[str],
        *,
        semantic_ok: bool,
        state: Any,
    ) -> None:
        self._b, self._ctx, self._key, self._scope = bundle, ctx, key, scope
        self._query, self._chunks = query, chunk_ids
        self._semantic_ok = semantic_ok and bundle.semantic is not None
        self._vector: list[float] | None = None
        self._state = state
        self.kind: str | None = None

    def _as_response(self, answer: CachedAnswer, request_id: str) -> LLMResponse:
        return LLMResponse(
            message=Message(role="assistant", content=answer.message),
            usage=Usage(prompt_tokens=0, completion_tokens=0),
            finish_reason="stop",
            latency_ms=0.0,
            provider="cache",
            model=answer.model,
            request_id=request_id,
            cost_estimate_usd=0.0,
        )

    async def lookup(self, request_id: str) -> LLMResponse | None:
        metrics = self._state.obs.metrics
        hit = await self._b.exact.lookup(self._key)
        if hit is not None:
            self.kind = "exact"
            metrics.cache_lookup("hit_exact")
            return self._as_response(hit, request_id)
        if self._semantic_ok and self._b.semantic is not None:
            found, self._vector = await self._b.semantic.lookup(
                self._scope, self._query, self._chunks
            )
            if found is not None:
                self.kind = "semantic"
                metrics.cache_lookup("hit_semantic")
                if found.audit:
                    await self._audit_semantic(found.similarity)
                return self._as_response(found.answer, request_id)
        metrics.cache_lookup("miss")
        return None

    async def _audit_semantic(self, similarity: float) -> None:
        audit = getattr(self._state, "audit", None)
        if audit is None:
            return
        try:
            await audit.append(
                tenant_id=self._ctx.tenant_id, actor_id=self._ctx.user_id,
                actor_roles=self._ctx.roles, action="cache.semantic_hit", resource="chat",
                decision="allow", rule_id="semantic_cache", run_id="", trace_id=self._ctx.trace_id,
                detail={"similarity": similarity, "chunks": len(self._chunks)},
            )  # fmt: skip
        except Exception:
            log.exception("audit write failed for a sampled semantic cache hit")

    async def store(self, resp: LLMResponse) -> None:
        answer = CachedAnswer(
            message=resp.message.content, provider=resp.provider, model=resp.model
        )
        await self._b.exact.store(self._key, answer)
        if self._semantic_ok and self._b.semantic is not None and self._vector is not None:
            self._b.semantic.store(self._scope, self._vector, self._chunks, answer)


def open_session(
    state: Any,
    ctx: RequestContext,
    *,
    messages: Sequence[Message],
    params: ChatParams,
    prompt_hash: str,
    rag: RagContext | None,
    memory_used: bool,
    history_messages: int,
    query: str,
    tools_offered: bool = False,
) -> CacheSession | None:
    bundle: CacheBundle | None = getattr(state, "cache", None)
    if bundle is None:
        return None
    verdict = cacheability(tools_offered=tools_offered, memory_used=memory_used)
    if not verdict.ok:
        return None
    chunk_ids = [c.chunk_id for c in rag.citations] if rag is not None else []
    corpus = rag.corpus_version if rag is not None else 0
    key = exact_key(
        tenant_id=ctx.tenant_id, roles=ctx.roles, messages=messages, params=params,
        prompt_hash=prompt_hash, corpus_version=corpus, chunk_ids=chunk_ids,
    )  # fmt: skip
    scope = f"{tenant_token(ctx.tenant_id)}:" + scope_digest(
        model=params.model, prompt_hash=prompt_hash, corpus_version=corpus, roles=ctx.roles
    )
    return CacheSession(
        bundle, ctx, key, scope, query, chunk_ids,
        semantic_ok=history_messages == 0, state=state,
    )  # fmt: skip
