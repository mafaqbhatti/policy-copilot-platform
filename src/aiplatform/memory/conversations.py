"""Conversation persistence (short-term memory storage). Tenant- and user-scoped.

A conversation belongs to exactly one (tenant, user). Another user in the same tenant who guesses
the conversation id gets `ConversationAccessError`, indistinguishable from "not found" at the API.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.engine import Connection

from aiplatform.db.schema import conversation_messages as cm
from aiplatform.db.schema import conversations as conv
from aiplatform.db.store import SqlStore
from aiplatform.gateway.types import Message, ToolCall


class ConversationAccessError(Exception):
    """The conversation does not exist for this user (or belongs to someone else)."""


class StoredConversation(BaseModel):
    conversation_id: str
    messages: list[Message] = Field(default_factory=list)
    seqs: list[int] = Field(default_factory=list)  # seq of each message, aligned with `messages`
    summary: str = ""
    summarized_upto: int = 0  # highest seq already folded into `summary`


def _now() -> datetime:
    return datetime.now(UTC)


class ConversationStore(SqlStore):
    async def append_turn(
        self,
        tenant_id: str,
        user_id: str,
        conversation_id: str,
        messages: Sequence[Message],
        *,
        run_id: str = "",
    ) -> None:
        """Create the conversation if new, then append messages atomically."""

        def work(c: Connection) -> None:
            now = _now()
            row = c.execute(
                sa.select(conv.c.user_id).where(
                    conv.c.tenant_id == tenant_id, conv.c.conversation_id == conversation_id
                )
            ).first()
            if row is None:
                c.execute(
                    sa.insert(conv).values(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        user_id=user_id,
                        summary="",
                        summarized_upto=0,
                        created_at=now,
                        updated_at=now,
                    )
                )
            elif row.user_id != user_id:
                raise ConversationAccessError(conversation_id)
            last = c.execute(
                sa.select(sa.func.coalesce(sa.func.max(cm.c.seq), 0)).where(
                    cm.c.tenant_id == tenant_id, cm.c.conversation_id == conversation_id
                )
            ).scalar_one()
            for offset, m in enumerate(messages, start=1):
                c.execute(
                    sa.insert(cm).values(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        seq=int(last) + offset,
                        role=m.role,
                        content=m.content,
                        tool_calls=[t.model_dump() for t in m.tool_calls],
                        tool_call_id=m.tool_call_id,
                        name=m.name,
                        run_id=run_id,
                        created_at=now,
                    )
                )
            c.execute(
                sa.update(conv)
                .where(conv.c.tenant_id == tenant_id, conv.c.conversation_id == conversation_id)
                .values(updated_at=now)
            )

        await self._run(tenant_id, work)

    async def load(
        self, tenant_id: str, user_id: str, conversation_id: str
    ) -> StoredConversation | None:
        """None for a brand-new id; raises ConversationAccessError for someone else's."""

        def work(c: Connection) -> StoredConversation | None:
            head = c.execute(
                sa.select(conv).where(
                    conv.c.tenant_id == tenant_id, conv.c.conversation_id == conversation_id
                )
            ).first()
            if head is None:
                return None
            if head.user_id != user_id:
                raise ConversationAccessError(conversation_id)
            rows = c.execute(
                sa.select(cm)
                .where(cm.c.tenant_id == tenant_id, cm.c.conversation_id == conversation_id)
                .order_by(cm.c.seq)
            ).all()
            return StoredConversation(
                conversation_id=conversation_id,
                messages=[
                    Message(
                        role=r.role,
                        content=r.content,
                        tool_calls=[ToolCall(**t) for t in (r.tool_calls or [])],
                        tool_call_id=r.tool_call_id,
                        name=r.name,
                    )
                    for r in rows
                ],
                seqs=[r.seq for r in rows],
                summary=head.summary,
                summarized_upto=head.summarized_upto,
            )

        return await self._run(tenant_id, work)

    async def set_summary(
        self, tenant_id: str, user_id: str, conversation_id: str, summary: str, upto: int
    ) -> None:
        def work(c: Connection) -> None:
            c.execute(
                sa.update(conv)
                .where(
                    conv.c.tenant_id == tenant_id,
                    conv.c.conversation_id == conversation_id,
                    conv.c.user_id == user_id,
                    conv.c.summarized_upto <= upto,  # never move the watermark backwards
                )
                .values(summary=summary, summarized_upto=upto)
            )

        await self._run(tenant_id, work)

    async def delete_conversation(self, tenant_id: str, user_id: str, conversation_id: str) -> bool:
        def work(c: Connection) -> bool:
            res = c.execute(
                sa.delete(conv).where(
                    conv.c.tenant_id == tenant_id,
                    conv.c.conversation_id == conversation_id,
                    conv.c.user_id == user_id,
                )
            )
            return bool(res.rowcount)

        return await self._run(tenant_id, work)

    async def delete_user(self, tenant_id: str, user_id: str) -> int:
        """Hard-delete every conversation of one user (right-to-erasure building block)."""

        def work(c: Connection) -> int:
            res = c.execute(
                sa.delete(conv).where(conv.c.tenant_id == tenant_id, conv.c.user_id == user_id)
            )
            return int(res.rowcount or 0)

        return await self._run(tenant_id, work)

    async def purge_older_than(self, tenant_id: str, days: int) -> int:
        """Retention: delete conversations not updated within `days`."""
        cutoff = _now() - timedelta(days=days)

        def work(c: Connection) -> int:
            res = c.execute(
                sa.delete(conv).where(conv.c.tenant_id == tenant_id, conv.c.updated_at < cutoff)
            )
            return int(res.rowcount or 0)

        return await self._run(tenant_id, work)
