"""Operator commands: `python -m aiplatform.cli ingest <folder>` and `seed-demo`.

These use the same settings and ingestion pipeline as the server, writing to the configured
database. Output is counts only, never document text.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from aiplatform.bootstrap import build_knowledge
from aiplatform.config import Settings, get_settings
from aiplatform.db.engine import make_engine_from_settings
from aiplatform.db.postgres_ddl import (
    create_postgres_schema,
    detect_pgvector,
    render_postgres_ddl,
)
from aiplatform.db.schema import metadata
from aiplatform.gateway.factory import build_llm_client
from aiplatform.retrieval.connector import ConnectorError, LocalFolderConnector
from aiplatform.retrieval.ingest import IngestPipeline
from aiplatform.retrieval.types import IngestReport
from aiplatform.tickets.service import TicketService

DEMO_TENANT = "acme"
DEMO_TICKETS = (
    ("alice", "VPN keeps disconnecting", "Drops every 10 minutes on the office wifi.", "T-1"),
    ("bob", "Laptop battery swollen", "The battery pushes up the trackpad.", "T-2"),
    ("alice", "Printer jam on floor 3", "Paper stuck in tray 2.", "T-3"),
)


async def ingest_folder(settings: Settings, tenant: str, folder: Path) -> IngestReport:
    repo = build_knowledge(settings)
    pipeline = IngestPipeline(
        repo,
        build_llm_client(settings),
        embedding_model=settings.embedding_model,
        chunk_size=settings.chunk_size_chars,
        chunk_overlap=settings.chunk_overlap_chars,
        max_pdf_pages=settings.ingest_max_pdf_pages,
    )
    connector = LocalFolderConnector(folder, max_file_bytes=settings.ingest_max_file_bytes)
    return await pipeline.run(tenant, connector)


def _print_report(tenant: str, report: IngestReport) -> None:
    print(
        f"tenant={tenant} created={report.created} updated={report.updated} "
        f"unchanged={report.unchanged} deleted={report.deleted} "
        f"quarantined={len(report.quarantined)} errors={len(report.errors)}"
    )


def init_db(settings: Settings, *, emit_sql: Path | None = None) -> str:
    """Idempotently initialize the database schema (or emit Postgres migration SQL)."""
    if emit_sql is not None:
        sql = render_postgres_ddl(embedding_dim=settings.embedding_dim, use_pgvector=True)
        emit_sql.parent.mkdir(parents=True, exist_ok=True)
        emit_sql.write_text(sql, encoding="utf-8", newline="\n")
        return f"wrote {emit_sql} (embedding_dim={settings.embedding_dim})"

    engine = make_engine_from_settings(settings)
    try:
        if engine.dialect.name == "sqlite":
            metadata.create_all(engine)
            return "initialized sqlite schema"
        if engine.dialect.name == "postgresql":
            use_pgvector = detect_pgvector(engine)
            create_postgres_schema(
                engine,
                embedding_dim=settings.embedding_dim,
                use_pgvector=use_pgvector,
            )
            return (
                f"initialized postgresql schema "
                f"(pgvector={use_pgvector}, embedding_dim={settings.embedding_dim})"
            )
        raise ValueError(f"unsupported database dialect: {engine.dialect.name}")
    finally:
        engine.dispose()


async def seed_demo(settings: Settings, corpus: Path) -> None:
    report = await ingest_folder(settings, DEMO_TENANT, corpus)
    _print_report(DEMO_TENANT, report)
    engine = make_engine_from_settings(settings)
    if engine.dialect.name == "sqlite":
        metadata.create_all(engine)
    tickets = TicketService(engine)
    created = 0
    for requester, title, description, ticket_id in DEMO_TICKETS:
        try:
            await tickets.create(DEMO_TENANT, requester, title, description, ticket_id=ticket_id)
            created += 1
        except IntegrityError:
            pass  # already seeded: running seed-demo twice is safe
    print(f"tenant={DEMO_TENANT} demo tickets created={created}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aiplatform.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ing = sub.add_parser("ingest", help="ingest a folder (with acl.yaml) for one tenant")
    ing.add_argument("folder", type=Path)
    ing.add_argument("--tenant", required=True)
    seed = sub.add_parser("seed-demo", help="load the sample corpus and tickets for tenant acme")
    seed.add_argument("--corpus", type=Path, default=Path("evals/corpus"))
    init = sub.add_parser("init-db", help="idempotently initialize the database schema")
    init.add_argument(
        "--emit-sql",
        type=Path,
        default=None,
        help="write PostgreSQL migration SQL to this path instead of connecting to DB",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    try:
        if args.cmd == "ingest":
            _print_report(
                args.tenant, asyncio.run(ingest_folder(settings, args.tenant, args.folder))
            )
        elif args.cmd == "init-db":
            print(init_db(settings, emit_sql=args.emit_sql))
        else:
            asyncio.run(seed_demo(settings, args.corpus))
    except ConnectorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
