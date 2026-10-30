"""Engine construction for the dev (SQLite) and production (Postgres) adapters."""

from __future__ import annotations

import threading
import weakref
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool


def make_engine(url: str) -> Engine:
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
    return sa.create_engine(url, pool_pre_ping=True)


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
