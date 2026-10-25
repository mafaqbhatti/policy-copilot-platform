"""Row-Level Security as defense in depth: even raw SQL with NO tenant predicate cannot cross
tenants once the app role and tenant setting are in force. Needs AIPLATFORM_TEST_PG_DSN."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from aiplatform.retrieval.types import ChunkInput, DocumentInput

pytestmark = pytest.mark.postgres


def _doc(source: str, text: str) -> DocumentInput:
    return DocumentInput(
        source=source,
        collection="hr",
        content_hash=f"h-{source}",
        allowed_roles=frozenset({"employee"}),
        chunks=[ChunkInput(ordinal=0, text=text, content_hash=f"c-{source}", embedding=[0.1] * 64)],
    )


async def test_rls_blocks_cross_tenant_reads_even_without_a_tenant_predicate(pg_repo: Any) -> None:
    await pg_repo.upsert_document("acme", _doc("a.md", "acme text"))
    await pg_repo.upsert_document("globex", _doc("g.md", "globex text"))

    with pg_repo.engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL ROLE aiplatform_app"))
        # no tenant set: policy compares against NULL, so nothing is visible
        assert conn.execute(sa.text("SELECT count(*) FROM chunks")).scalar_one() == 0

    with pg_repo.engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL ROLE aiplatform_app"))
        conn.execute(sa.text("SELECT set_config('app.tenant_id', 'acme', true)"))
        rows = conn.execute(sa.text("SELECT tenant_id, text FROM chunks")).all()  # no WHERE!
        assert [(r.tenant_id, r.text) for r in rows] == [("acme", "acme text")]
        for table in ("documents", "chunk_roles", "ingest_jobs", "corpus_state"):
            query = sa.text(f"SELECT DISTINCT tenant_id FROM {table}")  # noqa: S608
            tenants = {r[0] for r in conn.execute(query)}
            assert tenants <= {"acme"}, table


async def test_rls_with_check_blocks_writing_into_another_tenant(pg_repo: Any) -> None:
    with pytest.raises(sa.exc.DBAPIError), pg_repo.engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL ROLE aiplatform_app"))
        conn.execute(sa.text("SELECT set_config('app.tenant_id', 'acme', true)"))
        conn.execute(sa.text("INSERT INTO corpus_state (tenant_id, version) VALUES ('globex', 1)"))


async def test_rls_blocks_cross_tenant_updates_and_deletes(pg_repo: Any) -> None:
    await pg_repo.upsert_document("globex", _doc("g.md", "globex text"))
    with pg_repo.engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL ROLE aiplatform_app"))
        conn.execute(sa.text("SELECT set_config('app.tenant_id', 'acme', true)"))
        assert conn.execute(sa.text("UPDATE chunks SET text = 'pwned'")).rowcount == 0
        assert conn.execute(sa.text("DELETE FROM documents")).rowcount == 0
    assert await pg_repo.count_chunks("globex") == 1


def test_vector_backend_is_reported(pg_repo: Any) -> None:
    # Documents which vector path was exercised: "python" means pgvector was NOT available.
    assert pg_repo.vector_backend in {"python", "pgvector"}
