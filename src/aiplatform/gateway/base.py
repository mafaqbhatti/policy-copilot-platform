"""LLMClient interface (layer 01)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Literal, Protocol, overload, runtime_checkable

from aiplatform.gateway.types import (
    ChatParams,
    EmbeddingResponse,
    LLMChunk,
    LLMResponse,
    Message,
    ToolSpec,
)


@runtime_checkable
class LLMClient(Protocol):
    """Provider-neutral chat + embeddings client.

    Switching provider is a configuration change only: every implementation returns the
    same normalized types and raises the same normalized errors.
    """

    name: str

    @overload
    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        stream: Literal[False] = False,
        params: ChatParams,
    ) -> LLMResponse: ...

    @overload
    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        stream: Literal[True],
        params: ChatParams,
    ) -> AsyncIterator[LLMChunk]: ...

    async def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] | None = None,
        *,
        stream: bool = False,
        params: ChatParams,
    ) -> LLMResponse | AsyncIterator[LLMChunk]: ...

    async def embed(
        self, texts: Sequence[str], *, model: str, timeout_s: float = 30.0
    ) -> EmbeddingResponse: ...
