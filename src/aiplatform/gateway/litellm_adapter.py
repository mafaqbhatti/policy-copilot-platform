"""LiteLLM adapter (production provider path).

UNVERIFIED in the sandbox: no API keys, so no live call has ever been made through this
module. Only the library's public surface (acompletion/aembedding signatures and exception
classes) was checked against the installed litellm version. See docs/VERIFICATION.md.

All litellm types stay inside this file; callers only see normalized gateway types.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal, overload

import httpx

from aiplatform.gateway.pricing import PriceTable
from aiplatform.gateway.types import (
    ChatParams,
    EmbeddingResponse,
    FinishReason,
    LLMBadRequestError,
    LLMChunk,
    LLMError,
    LLMRateLimitError,
    LLMResponse,
    LLMServerError,
    LLMStreamInterrupted,
    LLMTimeoutError,
    Message,
    ToolCall,
    ToolCallDelta,
    ToolSpec,
    Usage,
)

_FINISH: dict[str, FinishReason] = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "content_filter",
}


def _finish(raw: str | None) -> FinishReason:
    return _FINISH.get(raw or "stop", "stop")


def _to_wire_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for m in messages:
        item: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            item["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                }
                for c in m.tool_calls
            ]
        if m.tool_call_id:
            item["tool_call_id"] = m.tool_call_id
        if m.name:
            item["name"] = m.name
        wire.append(item)
    return wire


def _to_wire_tools(tools: Sequence[ToolSpec] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
        }
        for t in tools
    ]


class LiteLLMClient:
    """LLMClient backed by the litellm library."""

    name = "litellm"

    def __init__(
        self,
        *,
        price_table: PriceTable | None = None,
        litellm_module: Any | None = None,
        embedding_dim: int | None = None,
    ) -> None:
        self._litellm: Any = litellm_module
        self._import_error: ImportError | None = None
        if self._litellm is None:
            try:
                self._litellm = importlib.import_module("litellm")
            except ImportError as exc:
                self._import_error = exc
        self._prices = price_table
        self._embedding_dim = embedding_dim

    def _require_litellm(self) -> Any:
        if self._litellm is None:
            if self._import_error is not None:
                raise self._import_error
            raise ImportError("litellm is not installed")
        return self._litellm

    # --- error normalization ----------------------------------------------
    def _normalize(self, exc: Exception, model: str) -> LLMError:
        ll = self._litellm
        if isinstance(exc, ll.Timeout):
            return LLMTimeoutError(str(exc), provider=self.name, model=model)
        if isinstance(exc, ll.RateLimitError):
            return LLMRateLimitError(
                str(exc), provider=self.name, model=model, retry_after_s=self._retry_after(exc)
            )
        if isinstance(
            exc,
            ll.InternalServerError | ll.ServiceUnavailableError | ll.APIConnectionError,
        ):
            return LLMServerError(str(exc), provider=self.name, model=model)
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and status >= 500:
            return LLMServerError(str(exc), provider=self.name, model=model)
        return LLMBadRequestError(str(exc), provider=self.name, model=model)

    @staticmethod
    def _retry_after(exc: Exception | httpx.Response) -> float | None:
        # VERIFY: header location on litellm exceptions (exc.headers vs exc.response.headers)
        headers = getattr(exc, "headers", None)
        if headers is None:
            response = getattr(exc, "response", None)
            headers = getattr(response, "headers", None)
        if not headers:
            return None
        raw = headers.get("retry-after") or headers.get("Retry-After")
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    # --- LLMClient -----------------------------------------------------------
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
    ) -> LLMResponse | AsyncIterator[LLMChunk]:
        request_id = params.request_id or f"llm-{uuid.uuid4().hex[:12]}"
        kwargs: dict[str, Any] = {
            "model": params.model,
            "messages": _to_wire_messages(messages),
            "timeout": params.timeout_s,
            **params.extra,
        }
        wire_tools = _to_wire_tools(tools)
        if wire_tools:
            kwargs["tools"] = wire_tools
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature
        if params.max_tokens is not None:
            kwargs["max_tokens"] = params.max_tokens
        if stream:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}
            return self._stream(kwargs, params.model, request_id)
        ll = self._require_litellm()
        started = time.monotonic()
        try:
            raw = await ll.acompletion(**kwargs)
        except Exception as exc:
            raise self._normalize(exc, params.model) from exc
        latency_ms = (time.monotonic() - started) * 1000.0
        choice = raw.choices[0]
        msg = choice.message
        calls = [
            ToolCall(
                id=tc.id or f"call-{i}",
                name=tc.function.name,
                arguments=json.loads(tc.function.arguments or "{}"),
            )
            for i, tc in enumerate(getattr(msg, "tool_calls", None) or [])
        ]
        usage = Usage(
            prompt_tokens=getattr(raw.usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(raw.usage, "completion_tokens", 0) or 0,
        )
        return LLMResponse(
            message=Message(role="assistant", content=msg.content or "", tool_calls=calls),
            usage=usage,
            finish_reason=_finish(choice.finish_reason),
            latency_ms=latency_ms,
            provider=self.name,
            model=params.model,
            request_id=request_id,
            cost_estimate_usd=self._prices.estimate(params.model, usage) if self._prices else None,
        )

    async def _stream(
        self, kwargs: dict[str, Any], model: str, request_id: str
    ) -> AsyncIterator[LLMChunk]:
        ll = self._require_litellm()
        delivered = False
        try:
            response = await ll.acompletion(**kwargs)
            async for part in response:
                delivered = True
                choice = part.choices[0] if part.choices else None
                delta = getattr(choice, "delta", None)
                deltas = [
                    ToolCallDelta(
                        index=tc.index,
                        id=tc.id,
                        name=getattr(tc.function, "name", None),
                        arguments_fragment=getattr(tc.function, "arguments", "") or "",
                    )
                    for tc in (getattr(delta, "tool_calls", None) or [])
                ]
                usage_raw = getattr(part, "usage", None)
                usage = (
                    Usage(
                        prompt_tokens=getattr(usage_raw, "prompt_tokens", 0) or 0,
                        completion_tokens=getattr(usage_raw, "completion_tokens", 0) or 0,
                    )
                    if usage_raw
                    else None
                )
                finish = getattr(choice, "finish_reason", None)
                yield LLMChunk(
                    delta_text=(getattr(delta, "content", None) or ""),
                    tool_call_deltas=deltas,
                    usage=usage,
                    finish_reason=_finish(finish) if finish else None,
                    provider=self.name,
                    model=model,
                    request_id=request_id,
                )
        except Exception as exc:
            if delivered:
                raise LLMStreamInterrupted(str(exc), provider=self.name, model=model) from exc
            raise self._normalize(exc, model) from exc

    async def _embed_gemini_rest(
        self, texts: Sequence[str], *, model: str, timeout_s: float
    ) -> EmbeddingResponse:
        """Pure-Python Gemini REST embeddings fallback when litellm native DLLs cannot load."""
        api_key = (
            os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        ).strip()
        if not api_key:
            raise LLMBadRequestError(
                "GEMINI_API_KEY is required for Gemini embeddings",
                provider=self.name,
                model=model,
            )
        model_id = model.removeprefix("gemini/").removeprefix("models/")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:batchEmbedContents"
        )
        started = time.monotonic()
        vectors: list[list[float]] = []
        prompt_tokens = 0
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                for i in range(0, len(texts), 100):
                    batch = texts[i : i + 100]
                    reqs: list[dict[str, Any]] = []
                    for text in batch:
                        entry: dict[str, Any] = {
                            "model": f"models/{model_id}",
                            "content": {"parts": [{"text": text}]},
                        }
                        if self._embedding_dim is not None:
                            entry["outputDimensionality"] = self._embedding_dim
                        reqs.append(entry)
                    resp: httpx.Response | None = None
                    for attempt in range(4):
                        resp = await client.post(
                            url,
                            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                            json={"requests": reqs},
                        )
                        if resp.status_code != 429 or attempt == 3:
                            break
                        retry_after = self._retry_after(resp)
                        await asyncio.sleep(
                            retry_after if retry_after is not None else 4.0 * (2**attempt)
                        )
                    assert resp is not None
                    if resp.status_code == 429:
                        raise LLMRateLimitError(resp.text, provider=self.name, model=model)
                    if resp.status_code >= 500:
                        raise LLMServerError(resp.text, provider=self.name, model=model)
                    if resp.status_code >= 400:
                        raise LLMBadRequestError(resp.text, provider=self.name, model=model)
                    payload = resp.json()
                    for item in payload.get("embeddings", []):
                        vectors.append([float(x) for x in item.get("values", [])])
                    usage_meta = payload.get("usageMetadata") or {}
                    prompt_tokens += int(usage_meta.get("promptTokenCount") or 0)
        except LLMError:
            raise
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(str(exc), provider=self.name, model=model) from exc
        except httpx.HTTPError as exc:
            raise LLMServerError(str(exc), provider=self.name, model=model) from exc
        return EmbeddingResponse(
            vectors=vectors,
            usage=Usage(prompt_tokens=prompt_tokens),
            provider=self.name,
            model=model,
            latency_ms=(time.monotonic() - started) * 1000.0,
            request_id=f"emb-{uuid.uuid4().hex[:12]}",
        )

    async def embed(
        self, texts: Sequence[str], *, model: str, timeout_s: float = 30.0
    ) -> EmbeddingResponse:
        if self._litellm is None and model.startswith("gemini/"):
            return await self._embed_gemini_rest(texts, model=model, timeout_s=timeout_s)
        ll = self._require_litellm()
        started = time.monotonic()
        kwargs: dict[str, Any] = {
            "model": model,
            "input": list(texts),
            "timeout": timeout_s,
        }
        if self._embedding_dim is not None:
            kwargs["dimensions"] = self._embedding_dim
        try:
            raw = await ll.aembedding(**kwargs)
        except Exception as exc:
            raise self._normalize(exc, model) from exc
        vectors = [list(map(float, item["embedding"])) for item in raw.data]
        usage_raw = getattr(raw, "usage", None)
        return EmbeddingResponse(
            vectors=vectors,
            usage=Usage(prompt_tokens=getattr(usage_raw, "prompt_tokens", 0) or 0),
            provider=self.name,
            model=model,
            latency_ms=(time.monotonic() - started) * 1000.0,
            request_id=f"emb-{uuid.uuid4().hex[:12]}",
        )
