"""RAG step shared by the chat endpoints (context assembly).

Retrieval always runs for the authenticated caller's tenant and roles; the ACL is enforced inside
the repository query. Returns None when RAG is not configured on this app.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from aiplatform.agent.events import CitationInfo
from aiplatform.api.context import RequestContext
from aiplatform.gateway.types import LLMError
from aiplatform.retrieval.answer import RagContext, build_context
from aiplatform.retrieval.retriever import Retriever
from aiplatform.retrieval.types import AccessFilter


async def retrieve_context(state: Any, ctx: RequestContext, question: str) -> RagContext | None:
    retriever: Retriever | None = getattr(state, "retriever", None)
    if retriever is None:
        return None
    access = AccessFilter(tenant_id=ctx.tenant_id, roles=ctx.roles)
    try:
        result = await retriever.retrieve(access, question)
    except LLMError as exc:  # embedding provider failure; degraded modes arrive in Milestone 6
        raise HTTPException(
            status_code=502, detail="Document search is temporarily unavailable."
        ) from exc
    return build_context(result)


def citation_infos(rag: RagContext | None) -> list[CitationInfo]:
    if rag is None:
        return []
    return [
        CitationInfo(
            number=c.number,
            chunk_id=c.chunk_id,
            source=c.source,
            title=c.title,
            heading=c.heading,
        )
        for c in rag.citations
    ]
