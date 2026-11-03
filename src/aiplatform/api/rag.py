"""RAG step shared by the chat endpoints (context assembly).

Retrieval always runs for the authenticated caller's tenant and roles; the ACL is enforced inside
the repository query. Returns None when RAG is not configured on this app.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException

from aiplatform.agent.events import CitationInfo
from aiplatform.api.context import RequestContext
from aiplatform.retrieval.answer import RagContext, build_context
from aiplatform.retrieval.retriever import Retriever
from aiplatform.retrieval.types import AccessFilter

RETRIEVAL_DEGRADED_NOTICE = (
    "Note: document search is temporarily unavailable, so this answer is not based on company "
    "documents and has no citations. Please verify it with the policy owner."
)
RETRIEVAL_REFUSED_TEXT = (
    "Document search is temporarily unavailable, so I can't answer policy questions right now. "
    "Please try again in a few minutes."
)
log = logging.getLogger(__name__)


async def retrieve_degradable(
    state: Any, ctx: RequestContext, question: str
) -> tuple[RagContext | None, bool]:
    """Retrieve context. Returns (context, degraded).

    If the vector store or embedding provider fails, `retrieval_failure_mode` decides: "degrade"
    returns (None, True) so the caller answers without documents and discloses it; "refuse" raises
    a 503 with a clear message. Access-control checks live inside the retriever, so a failure can
    never widen what is returned.
    """
    retriever: Retriever | None = getattr(state, "retriever", None)
    if retriever is None:
        return None, False
    access = AccessFilter(tenant_id=ctx.tenant_id, roles=ctx.roles)
    try:
        result = await retriever.retrieve(access, question)
    except Exception as exc:  # any store/provider failure; never include its text in a response
        log.warning(
            "retrieval failed",
            extra={"event": "retrieval_failed", "error_type": type(exc).__name__},
        )
        stats = getattr(state, "resilience_stats", None)
        if stats is not None:
            stats.emit("retrieval_failure", "retriever")
        if state.settings.retrieval_failure_mode == "refuse":
            raise HTTPException(status_code=503, detail=RETRIEVAL_REFUSED_TEXT) from exc
        return None, True
    return build_context(result), False


async def retrieve_context(state: Any, ctx: RequestContext, question: str) -> RagContext | None:
    rag, _ = await retrieve_degradable(state, ctx, question)
    return rag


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
