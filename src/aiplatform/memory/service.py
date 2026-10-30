"""Memory facade used by the chat routes: prepare context before a turn, record it after.

Everything memory contributes to a prompt is UNTRUSTED context (summary, facts) or plain history;
nothing from memory is ever placed in the system layer.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from aiplatform.api.context import RequestContext
from aiplatform.gateway.types import Message
from aiplatform.memory.conversations import ConversationStore, StoredConversation
from aiplatform.memory.extract import DefaultFactGuard, FactExtractor, FactGuard
from aiplatform.memory.facts import FactStore, MemoryFact
from aiplatform.memory.short_term import RollingSummarizer, fit_history
from aiplatform.memory.tokens import TokenCounter
from aiplatform.observability.logging import get_logger
from aiplatform.prompts.composer import wrap_untrusted
from aiplatform.textutil import tokenize

log = get_logger("memory.service")


@dataclass(frozen=True)
class MemoryConfig:
    history_budget_tokens: int = 3000
    max_facts_in_prompt: int = 8
    summarize: bool = True
    extract_facts: bool = False  # off by default: storing facts about people is opt-in


@dataclass
class MemoryContext:
    conversation_id: str
    history: list[Message] = field(default_factory=list)
    untrusted: list[str] = field(default_factory=list)
    trimmed: int = 0


def select_facts(facts: list[MemoryFact], query: str, limit: int) -> list[MemoryFact]:
    """Rank by word overlap with the query, then recency (input is newest first)."""
    q = set(tokenize(query))
    scored = [(len(q & set(tokenize(f.text))), -i, f) for i, f in enumerate(facts)]
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [f for _, _, f in scored[:limit]]


class MemoryService:
    def __init__(
        self,
        conversations: ConversationStore,
        facts: FactStore,
        counter: TokenCounter,
        config: MemoryConfig,
        *,
        summarizer: RollingSummarizer | None = None,
        extractor: FactExtractor | None = None,
        guard: FactGuard | None = None,
    ) -> None:
        self.guard: FactGuard = guard or DefaultFactGuard()
        self.conversations = conversations
        self.facts = facts
        self.counter = counter
        self.config = config
        self._summarizer = summarizer
        self._extractor = extractor
        self._tasks: set[asyncio.Task[None]] = set()

    async def prepare(self, ctx: RequestContext, conversation_id: str, query: str) -> MemoryContext:
        """Raises ConversationAccessError if the id belongs to another user."""
        conv = await self.conversations.load(ctx.tenant_id, ctx.user_id, conversation_id)
        out = MemoryContext(conversation_id=conversation_id)
        if conv is not None:
            fitted = fit_history(conv.messages, self.config.history_budget_tokens, self.counter)
            out.history = fitted.messages
            out.trimmed = fitted.dropped
            if conv.summary:
                out.untrusted.append(
                    wrap_untrusted("conversation_summary", conv.summary, source="earlier turns")
                )
        visible = await self.facts.list_visible(ctx.tenant_id, ctx.user_id)
        chosen = select_facts(visible, query, self.config.max_facts_in_prompt)
        if chosen:
            body = "\n".join(f"- {f.text}" for f in chosen)
            out.untrusted.insert(0, wrap_untrusted("user_memory", body, source="saved facts"))
        return out

    async def record(
        self,
        ctx: RequestContext,
        conversation_id: str,
        run_id: str,
        user_text: str,
        assistant_text: str,
    ) -> None:
        """Persist one finished turn, then fold summaries / extract facts in the background."""
        await self.conversations.append_turn(
            ctx.tenant_id,
            ctx.user_id,
            conversation_id,
            [
                Message(role="user", content=user_text),
                Message(role="assistant", content=assistant_text),
            ],
            run_id=run_id,
        )
        if (self._summarizer and self.config.summarize) or (
            self._extractor and self.config.extract_facts
        ):
            task = asyncio.create_task(
                self._after_turn(ctx, conversation_id, run_id, user_text),
                name=f"memory-after-turn-{run_id}",
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _after_turn(
        self, ctx: RequestContext, conversation_id: str, run_id: str, user_text: str
    ) -> None:
        try:
            if self._summarizer and self.config.summarize:
                conv: StoredConversation | None = await self.conversations.load(
                    ctx.tenant_id, ctx.user_id, conversation_id
                )
                if conv is not None:
                    await self._summarizer.refresh(
                        ctx.tenant_id, ctx.user_id, conv, self.config.history_budget_tokens
                    )
            if self._extractor and self.config.extract_facts:
                await self._extractor.extract_and_store(
                    ctx.tenant_id, ctx.user_id, conversation_id, run_id, [user_text]
                )
        except Exception:
            log.exception("memory after-turn failed", extra={"run_id": run_id})

    async def drain(self) -> None:
        """Wait for background work (tests, graceful shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
