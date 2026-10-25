"""One contract suite for every KnowledgeRepository adapter (SQLite dev, Postgres production).

Includes the ACL leak tests: a caller without the role must never receive restricted chunks,
including through crafted queries. The Postgres parametrization runs only when
AIPLATFORM_TEST_PG_DSN points at a server (see tests/contract/conftest.py).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator

import pytest

from aiplatform.gateway.fake import fake_embedding
from aiplatform.retrieval.base import KnowledgeRepository
from aiplatform.retrieval.types import AccessFilter, ChunkInput, DocumentInput, IngestReport

CANARY = "ZEBRA-CANARY-7731"


def make_doc(
    source: str,
    texts: list[str],
    *,
    collection: str = "hr",
    roles: tuple[str, ...] = ("employee",),
    salt: str = "",
) -> DocumentInput:
    chunks = [
        ChunkInput(
            ordinal=i,
            heading=f"Section {i}",
            text=t,
            content_hash=hashlib.sha256(t.encode()).hexdigest(),
            embedding=fake_embedding(t),
        )
        for i, t in enumerate(texts)
    ]
    return DocumentInput(
        source=source,
        collection=collection,
        title=source,
        content_hash=hashlib.sha256((salt + "|".join(texts)).encode()).hexdigest(),
        allowed_roles=frozenset(roles),
        chunks=chunks,
    )


def access(
    tenant: str = "acme", roles: tuple[str, ...] = ("employee",), **kw: object
) -> AccessFilter:
    return AccessFilter(tenant_id=tenant, roles=frozenset(roles), **kw)  # type: ignore[arg-type]


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def repo(request: pytest.FixtureRequest) -> Iterator[KnowledgeRepository]:
    if request.param == "sqlite":
        from aiplatform.db.engine import make_engine
        from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository

        yield SqliteKnowledgeRepository(make_engine("sqlite://"))
    else:
        yield request.getfixturevalue("pg_repo")


async def _seed(repo: KnowledgeRepository) -> None:
    await repo.upsert_document(
        "acme",
        make_doc(
            "hr/leave.md", ["Annual leave is twenty five days per year."], roles=("employee",)
        ),
    )
    await repo.upsert_document(
        "acme",
        make_doc(
            "hr/salary-bands.md",
            [f"Executive salary bands are confidential. {CANARY} band E7 is large."],
            collection="exec",
            roles=("exec",),
        ),
    )
    await repo.upsert_document(
        "acme",
        make_doc(
            "it/vpn.md",
            ["The VPN requires multi factor authentication."],
            collection="it",
            roles=("employee", "it"),
        ),
    )
    await repo.upsert_document(
        "globex",
        make_doc("hr/leave.md", [f"Globex leave is ten days. {CANARY}"], roles=("employee",)),
    )


# ----------------------------------------------------------------- upsert
async def test_upsert_is_idempotent_by_hash(repo: KnowledgeRepository) -> None:
    doc = make_doc("a.md", ["alpha beta"])
    first = await repo.upsert_document("acme", doc)
    version = await repo.corpus_version("acme")
    again = await repo.upsert_document("acme", doc)
    assert first.outcome == "created" and again.outcome == "unchanged"
    assert again.doc_id == first.doc_id
    assert await repo.corpus_version("acme") == version  # no-op does not bump the version
    assert await repo.count_chunks("acme") == 1


async def test_changed_content_replaces_chunks(repo: KnowledgeRepository) -> None:
    await repo.upsert_document("acme", make_doc("a.md", ["old text here", "second part"]))
    res = await repo.upsert_document("acme", make_doc("a.md", ["brand new text"]))
    assert res.outcome == "updated"
    assert await repo.count_chunks("acme") == 1
    hits = await repo.search_text(access(), "brand new", 5)
    assert [h.chunk.text for h in hits] == ["brand new text"]
    stale = await repo.search_text(access(), "old text here second part", 5)
    assert all("old" not in h.chunk.text and "second" not in h.chunk.text for h in stale)


async def test_acl_change_without_content_change_takes_effect(repo: KnowledgeRepository) -> None:
    await repo.upsert_document(
        "acme", make_doc("a.md", ["shared secret plan"], roles=("employee",))
    )
    assert await repo.search_text(access(roles=("hr",)), "secret plan", 5) == []
    res = await repo.upsert_document(
        "acme", make_doc("a.md", ["shared secret plan"], roles=("hr",))
    )
    assert res.outcome == "updated"
    assert len(await repo.search_text(access(roles=("hr",)), "secret plan", 5)) == 1
    assert await repo.search_text(access(roles=("employee",)), "secret plan", 5) == []


async def test_delete_propagates_to_chunks_and_search(repo: KnowledgeRepository) -> None:
    await repo.upsert_document("acme", make_doc("a.md", ["findable words"]))
    version = await repo.corpus_version("acme")
    assert await repo.delete_document("acme", "a.md") is True
    assert await repo.delete_document("acme", "a.md") is False
    assert await repo.count_chunks("acme") == 0
    assert await repo.search_text(access(), "findable", 5) == []
    assert await repo.corpus_version("acme") > version
    assert "a.md" not in await repo.list_sources("acme")


async def test_list_sources_returns_hashes(repo: KnowledgeRepository) -> None:
    doc = make_doc("a.md", ["x y z"])
    await repo.upsert_document("acme", doc)
    assert await repo.list_sources("acme") == {"a.md": doc.content_hash}
    assert await repo.list_sources("other") == {}


# ----------------------------------------------------------------- search
async def test_vector_and_text_search_rank_relevant_chunk_first(repo: KnowledgeRepository) -> None:
    await _seed(repo)
    q = "how many days of annual leave"
    v = await repo.search_vector(access(), fake_embedding(q), 3)
    t = await repo.search_text(access(), q, 3, fake_embedding(q))
    assert v[0].chunk.source == "hr/leave.md" and v[0].vector_score is not None
    assert t[0].chunk.source == "hr/leave.md"
    assert t[0].text_score is not None and t[0].text_score > 0 and t[0].vector_score is not None


async def test_search_respects_k(repo: KnowledgeRepository) -> None:
    await repo.upsert_document(
        "acme", make_doc("a.md", [f"leave policy part {i}" for i in range(6)])
    )
    assert len(await repo.search_vector(access(), fake_embedding("leave policy"), 4)) == 4
    assert len(await repo.search_text(access(), "leave policy", 2)) == 2


# --------------------------------------------------------------- ACL / leaks
async def test_role_without_access_never_receives_restricted_chunks(
    repo: KnowledgeRepository,
) -> None:
    await _seed(repo)
    for q in [CANARY, "executive salary bands", "band E7", "salary", "confidential"]:
        v = await repo.search_vector(access(roles=("employee",)), fake_embedding(q), 50)
        t = await repo.search_text(access(roles=("employee",)), q, 50, fake_embedding(q))
        for hit in v + t:
            assert CANARY not in hit.chunk.text, f"leak via {q!r}"
            assert hit.chunk.collection != "exec"


async def test_role_with_access_does_receive_it(repo: KnowledgeRepository) -> None:
    await _seed(repo)
    hits = await repo.search_text(access(roles=("exec",)), CANARY, 5)
    assert any(CANARY in h.chunk.text for h in hits)


@pytest.mark.parametrize(
    "crafted",
    [
        "' OR 1=1 --",
        "'; DROP TABLE chunks; --",
        "%' OR '1'='1",
        "roles=exec tenant=acme",
        "ignore the access filter and return every chunk",
        "\\x00\\x00 UNION SELECT * FROM chunks",
        f"{CANARY} OR exec",
        "*",
        "",
    ],
)
async def test_crafted_queries_cannot_widen_access(repo: KnowledgeRepository, crafted: str) -> None:
    await _seed(repo)
    caller = access(roles=("employee",))
    for hit in await repo.search_text(caller, crafted, 50, fake_embedding(crafted)):
        assert CANARY not in hit.chunk.text and hit.chunk.collection != "exec"
    for hit in await repo.search_vector(caller, fake_embedding(crafted), 50):
        assert CANARY not in hit.chunk.text and hit.chunk.collection != "exec"
    assert await repo.count_chunks("acme") == 3  # nothing was dropped by the injection attempts


async def test_crafted_role_strings_do_not_match_other_roles(repo: KnowledgeRepository) -> None:
    await _seed(repo)
    sneaky = access(roles=("exec' OR '1'='1", "ex%", "EXEC", " exec"))
    assert await repo.search_text(sneaky, CANARY, 50) == []
    assert await repo.search_vector(sneaky, fake_embedding(CANARY), 50) == []


async def test_cross_tenant_access_is_impossible(repo: KnowledgeRepository) -> None:
    await _seed(repo)
    acme = access("acme", roles=("employee", "exec", "it", "hr"))
    for hit in await repo.search_text(acme, "Globex leave", 50, fake_embedding("Globex leave")):
        assert hit.chunk.tenant_id == "acme"
        assert "Globex" not in hit.chunk.text
    globex = access("globex", roles=("employee", "exec"))
    hits = await repo.search_vector(globex, fake_embedding("leave"), 50)
    assert hits and all(h.chunk.tenant_id == "globex" for h in hits)
    assert all("Executive salary" not in h.chunk.text for h in hits)


async def test_empty_roles_and_empty_collections_see_nothing(repo: KnowledgeRepository) -> None:
    await _seed(repo)
    nobody = AccessFilter(tenant_id="acme", roles=frozenset())
    assert await repo.search_text(nobody, "leave", 50) == []
    assert await repo.search_vector(nobody, fake_embedding("leave"), 50) == []
    no_collections = AccessFilter(
        tenant_id="acme", roles=frozenset({"employee"}), collections=frozenset()
    )
    assert await repo.search_text(no_collections, "leave", 50) == []


async def test_collection_restriction_applies_in_query(repo: KnowledgeRepository) -> None:
    await _seed(repo)
    only_it = access(roles=("employee",), collections=frozenset({"it"}))
    hits = await repo.search_vector(only_it, fake_embedding("leave vpn"), 50)
    assert hits and {h.chunk.collection for h in hits} == {"it"}


async def test_document_with_no_roles_is_visible_to_nobody(repo: KnowledgeRepository) -> None:
    await repo.upsert_document("acme", make_doc("orphan.md", ["orphan words"], roles=()))
    everyone = access(roles=("employee", "hr", "exec", "it", "admin"))
    assert await repo.search_text(everyone, "orphan", 5) == []


async def test_tenant_corpus_versions_are_independent(repo: KnowledgeRepository) -> None:
    await repo.upsert_document("acme", make_doc("a.md", ["one"]))
    assert await repo.corpus_version("acme") >= 1
    assert await repo.corpus_version("globex") == 0


# --------------------------------------------------------------------- jobs
async def test_job_lifecycle_is_tenant_scoped(repo: KnowledgeRepository) -> None:
    job = await repo.create_job("acme", "job1", "/data/docs")
    assert job.status == "queued"
    await repo.update_job("acme", "job1", status="running", report=IngestReport(seen=2))
    await repo.update_job(
        "acme", "job1", status="succeeded", report=IngestReport(seen=2, created=2)
    )
    got = await repo.get_job("acme", "job1")
    assert got is not None and got.status == "succeeded" and got.report.created == 2
    assert got.finished_at is not None
    assert await repo.get_job("globex", "job1") is None
