"""Engine construction for the dev (SQLite) and production (Postgres) adapters.

Pooler modes for PostgreSQL (psycopg 3.3.9 + SQLAlchemy 2.1.10):
- `direct`: direct connection to Postgres (port 5432). Prepared statements enabled.
- `session`: session-level pooler (e.g. Supavisor session mode, port 5432). Prepared statements
  stay scoped to the pinned backend session.
- `transaction`: transaction-level pooler (e.g. Supavisor transaction mode, port 6543). Disables
  psycopg server-side prepared statements (`prepare_threshold=None`) because backend connections
  are multiplexed per transaction; RLS uses `SET LOCAL ROLE` and `set_config(..., true)`, which
  are transaction-scoped.
  # VERIFY: Supavisor transaction pooling + SET LOCAL ROLE + prepare_threshold=None on Supabase.
"""

from __future__ import annotations

import threading
import weakref
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

if TYPE_CHECKING:
    from aiplatform.config.settings import Settings

PoolerMode = Literal["direct", "session", "transaction"]
SslMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]


@dataclass(frozen=True)
class EngineOptions:
    pool_size: int = 5
    max_overflow: int = 5
    pool_recycle_s: int = 1800
    connect_timeout_s: int = 10
    sslmode: SslMode = "prefer"
    pooler_mode: PoolerMode = "direct"


def build_postgres_engine_kwargs(options: EngineOptions) -> dict[str, Any]:
    """Translate EngineOptions into SQLAlchemy + psycopg3 `create_engine` keyword arguments."""
    connect_args: dict[str, Any] = {
        "connect_timeout": options.connect_timeout_s,
        "sslmode": options.sslmode,
    }
    if options.pooler_mode == "transaction":
        # psycopg 3 `Connection.connect(..., prepare_threshold=None)` disables server-side
        # prepared statements, which are unsafe across PgBouncer / Supavisor transaction pools.
        connect_args["prepare_threshold"] = None
    return {
        "pool_pre_ping": True,
        "pool_size": options.pool_size,
        "max_overflow": options.max_overflow,
        "pool_recycle": options.pool_recycle_s,
        "connect_args": connect_args,
    }


def make_engine(url: str, *, options: EngineOptions | None = None) -> Engine:
    """Create a sync engine. Repositories wrap calls in asyncio.to_thread (decision D-011)."""
    if url.startswith("sqlite"):
        kwargs: dict[str, Any] = {"connect_args": {"check_same_thread": False}}
        path = url.removeprefix("sqlite:///")
        if url.startswith("sqlite:///") and path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        if url in {"sqlite://", "sqlite:///:memory:"}:
            kwargs["poolclass"] = StaticPool  # one shared connection for in-memory test DBs
        engine = sa.create_engine(url, **kwargs)

        @sa.event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn: Any, _record: Any) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")  # needed for ON DELETE CASCADE
            cursor.close()

        return engine
    if options is None:
        return sa.create_engine(url, pool_pre_ping=True)
    return sa.create_engine(url, **build_postgres_engine_kwargs(options))


def make_engine_from_settings(settings: Settings, *, url: str | None = None) -> Engine:
    """Create an engine using the configured URL and PostgreSQL pool/SSL/pooler options."""
    opts = EngineOptions(
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle_s=settings.db_pool_recycle_s,
        connect_timeout_s=settings.db_connect_timeout_s,
        sslmode=settings.db_sslmode,
        pooler_mode=settings.db_pooler_mode,
    )
    return make_engine(url or settings.db_url, options=opts)


_LOCKS: weakref.WeakKeyDictionary[Engine, threading.RLock] = weakref.WeakKeyDictionary()
_LOCKS_GUARD = threading.Lock()


def engine_guard(engine: Engine) -> AbstractContextManager[Any]:
    """Serialize use of an engine whose pool is a single shared connection (in-memory SQLite).

    A sqlite3 connection must not be used by two threads at once; file-based SQLite and Postgres
    pools hand each caller its own connection, so they need no lock.
    """
    if not isinstance(engine.pool, StaticPool):
        return nullcontext()
    with _LOCKS_GUARD:
        lock = _LOCKS.get(engine)
        if lock is None:
            lock = _LOCKS[engine] = threading.RLock()
    return lock


def is_sqlite(engine: Engine) -> bool:
    return engine.dialect.name == "sqlite"
