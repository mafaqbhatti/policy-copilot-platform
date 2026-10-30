"""Answering with numbered citations (layer 03).

Retrieved chunks are delimited as untrusted data and numbered [1..n]; the citation table maps each
number to a chunk id from THIS retrieval. Citation validity (numbers must exist in the table) is
checked on the model's output. Below the relevance threshold the assistant says it does not know,
deterministically and without calling the model (nothing to guess from, nothing to pay for).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel, Field

from aiplatform.gateway.types import Message
from aiplatform.prompts.composer import wrap_untrusted
from aiplatform.retrieval.retriever import RetrievalResult

NO_ANSWER_TEXT = (
    "I don't know based on the company documents I have access to. "
    "Please check with HR or IT directly."
)
_CITE = re.compile(r"\[(\d{1,3})\]")


class Citation(BaseModel):
    number: int
    chunk_id: str
    doc_id: str
    source: str
    title: str
    heading: str


class CitationCheck(BaseModel):
    cited: list[int] = Field(default_factory=list)
    invalid: list[int] = Field(default_factory=list)
    chunk_ids: list[str] = Field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.invalid


class RagContext(BaseModel):
    retrieval_id: str
    citations: list[Citation] = Field(default_factory=list)
    context_messages: list[Message] = Field(default_factory=list)
    answerable: bool = False
    corpus_version: int = 0


def build_context(result: RetrievalResult) -> RagContext:
    """Turn a retrieval into untrusted-delimited, numbered context for the model."""
    if result.below_threshold:
        return RagContext(
            retrieval_id=result.retrieval_id,
            answerable=False,
            corpus_version=result.corpus_version,
        )
    citations: list[Citation] = []
    blocks: list[str] = []
    for number, hit in enumerate(result.chunks, start=1):
        chunk = hit.chunk
        citations.append(
            Citation(
                number=number,
                chunk_id=chunk.chunk_id,
                doc_id=chunk.doc_id,
                source=chunk.source,
                title=chunk.title,
                heading=chunk.heading,
            )
        )
        label = f"[{number}] {chunk.title}" + (f" > {chunk.heading}" if chunk.heading else "")
        blocks.append(wrap_untrusted("document", f"{label}\n{chunk.text}", source=chunk.source))
    return RagContext(
        retrieval_id=result.retrieval_id,
        citations=citations,
        context_messages=[Message(role="user", content="\n\n".join(blocks))],
        answerable=True,
        corpus_version=result.corpus_version,
    )


def validate_citations(text: str, citations: Sequence[Citation]) -> CitationCheck:
    """Every [n] in the answer must refer to a chunk from this retrieval."""
    known = {c.number: c.chunk_id for c in citations}
    cited = sorted({int(m) for m in _CITE.findall(text)})
    invalid = [n for n in cited if n not in known]
    return CitationCheck(
        cited=cited,
        invalid=invalid,
        chunk_ids=[known[n] for n in cited if n in known],
    )
