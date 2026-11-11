"""Build the memory service from settings (dev SQLite or Postgres via AIPLATFORM_DB_URL)."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from aiplatform.config import Settings
from aiplatform.db.engine import make_engine_from_settings
from aiplatform.db.schema import metadata
from aiplatform.gateway.base import LLMClient
from aiplatform.memory.conversations import ConversationStore
from aiplatform.memory.extract import DefaultFactGuard, FactExtractor
from aiplatform.memory.facts import FactStore
from aiplatform.memory.service import MemoryConfig, MemoryService
from aiplatform.memory.short_term import RollingSummarizer
from aiplatform.memory.tokens import ApproxTokenCounter


def build_memory(
    settings: Settings, llm: LLMClient, *, engine: Engine | None = None
) -> MemoryService:
    engine = engine or make_engine_from_settings(settings)
    if engine.dialect.name == "sqlite":
        metadata.create_all(engine)
    else:
        # Postgres schema (tables + RLS) is created by the Postgres adapter / migrations.
        with engine.connect() as conn:
            conn.execute(sa.text("SELECT 1 FROM conversations LIMIT 1"))
    counter = ApproxTokenCounter(settings.chars_per_token)
    conversations = ConversationStore(engine)
    facts = FactStore(engine, retention_days=settings.memory_fact_retention_days)
    fast = settings.model_for_tier("fast")
    return MemoryService(
        conversations,
        facts,
        counter,
        MemoryConfig(
            history_budget_tokens=settings.memory_history_budget_tokens,
            max_facts_in_prompt=settings.memory_max_facts_in_prompt,
            summarize=settings.memory_summarize,
            extract_facts=settings.memory_extract_facts,
        ),
        summarizer=RollingSummarizer(
            llm,
            conversations,
            counter,
            model=fast,
            max_summary_tokens=settings.memory_summary_max_tokens,
            timeout_s=settings.llm_timeout_s,
        ),
        extractor=FactExtractor(
            llm,
            facts,
            DefaultFactGuard(),
            model=fast,
            max_facts_per_turn=settings.memory_max_facts_per_turn,
            timeout_s=settings.llm_timeout_s,
        ),
    )
