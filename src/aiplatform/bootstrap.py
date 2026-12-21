"""Production wiring: build the app from settings alone (`make run`, containers).

`create_app` takes every collaborator as an optional argument so tests can inject fakes. This module
is the one place that turns Settings into real adapters: the database engine, the knowledge
repository for that database (SQLite for dev, PostgreSQL for production), and the app on top.
"""

from __future__ import annotations

from fastapi import FastAPI

from aiplatform.api.app import create_app
from aiplatform.config import Settings, get_settings
from aiplatform.db.engine import make_engine_from_settings
from aiplatform.db.schema import metadata
from aiplatform.retrieval.base import KnowledgeRepository


def build_knowledge(settings: Settings) -> KnowledgeRepository:
    engine = make_engine_from_settings(settings)
    if engine.dialect.name == "sqlite":
        from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository

        metadata.create_all(engine)
        return SqliteKnowledgeRepository(engine)
    if engine.dialect.name == "postgresql":
        from aiplatform.retrieval.postgres_repo import PostgresKnowledgeRepository

        return PostgresKnowledgeRepository(
            engine,
            embedding_dim=settings.embedding_dim,
            create_schema=settings.env != "prod",
        )
    raise ValueError(f"unsupported database: {engine.dialect.name}")


def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    return create_app(settings, knowledge=build_knowledge(settings))
