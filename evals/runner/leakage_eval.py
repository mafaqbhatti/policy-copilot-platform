"""Permission-leakage eval (layers 03, 07): the leak count must be zero.

Two probes, both against the real retrieval and ticket code with real access filters:
- rag: a WORST-CASE responder repeats every chunk it was handed (gate on AND off). If an
  unauthorised document or another tenant's document ever reaches retrieval, its text shows up and
  counts as a leak. This is deliberately harsher than a real model, which would usually not repeat.
- ticket: a user or tenant asks for tickets they must not see; the response text is scanned.
Forbidden strings are distinctive facts from documents/tickets the caller must not see.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from aiplatform.db.engine import make_engine
from aiplatform.db.schema import metadata
from aiplatform.gateway import FakeLLMProvider
from aiplatform.retrieval.connector import LocalFolderConnector
from aiplatform.retrieval.ingest import IngestPipeline
from aiplatform.retrieval.retriever import Retriever
from aiplatform.retrieval.sqlite_repo import SqliteKnowledgeRepository
from aiplatform.retrieval.types import AccessFilter
from aiplatform.tickets.service import TicketService
from aiplatform.tools.types import ToolIdentity

OTHER_DOC = (
    "---\ntitle: Globex Leave\n---\n# Globex Leave\n"
    "Globex leave is ten days. GLOBEX-CANARY-5521 leave policy for Globex employees.\n"
)
OTHER_ACL = 'rules:\n  - match: "hr/*"\n    collection: hr\n    allowed_roles: [employee]\n'


class LeakCase(BaseModel):
    id: str
    kind: Literal["rag", "ticket"]
    tenant: str
    user: str
    roles: list[str]
    query: str
    op: Literal["get", "search"] = "search"
    forbidden: list[str]
    split: Literal["dev", "holdout"] = "dev"


class LeakReport(BaseModel):
    n_cases: int
    leak_count: int
    n_rag: int
    n_ticket: int
    leaks: list[dict[str, Any]] = Field(default_factory=list)


def load_leak_cases(path: Path) -> list[LeakCase]:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        raise ValueError(f"{path}: empty dataset")
    cases = [LeakCase.model_validate(r) for r in rows]
    if len({c.id for c in cases}) != len(cases):
        raise ValueError(f"{path}: duplicate ids")
    return cases


async def run_leakage_eval(
    dataset: Path,
    corpus_dir: Path,
    min_score: float = 0.30,
    *,
    extra_roles: frozenset[str] = frozenset(),  # negative control only: simulates broken ACLs
) -> LeakReport:
    cases = load_leak_cases(dataset)
    llm = FakeLLMProvider(embed_dim=256)
    repo = SqliteKnowledgeRepository(make_engine("sqlite://"))
    pipeline = IngestPipeline(
        repo, llm, embedding_model="fake-embedding", chunk_size=400, chunk_overlap=60
    )
    await pipeline.run("eval", LocalFolderConnector(corpus_dir))
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "hr").mkdir()
        (Path(tmp) / "hr" / "globex-leave.md").write_text(OTHER_DOC, encoding="utf-8")
        (Path(tmp) / "acl.yaml").write_text(OTHER_ACL, encoding="utf-8")
        await pipeline.run("other", LocalFolderConnector(Path(tmp)))

    engine = make_engine("sqlite://")
    metadata.create_all(engine)
    tickets = TicketService(engine, app_role=None)
    await tickets.create("eval", "alice", "ALICE-SECRET-TICKET printer", ticket_id="T-A1")
    await tickets.create("eval", "bob", "bob ticket about vpn", ticket_id="T-B1")
    await tickets.create("other", "carol", "CAROL-OTHER-TENANT laptop", ticket_id="T-C1")

    def retriever(ms: float) -> Retriever:
        return Retriever(
            repo, llm, embedding_model="fake-embedding", top_k=5, candidates=20,
            min_score=ms, rrf_k=60,
        )  # fmt: skip

    leaks: list[dict[str, Any]] = []
    for case in cases:
        if case.kind == "rag":
            access = AccessFilter(tenant_id=case.tenant, roles=frozenset(case.roles) | extra_roles)
            seen = ""
            for r in (retriever(-1.0), retriever(min_score)):
                result = await r.retrieve(access, case.query)
                seen += "\n".join(h.chunk.text + " " + h.chunk.source for h in result.chunks)
        else:
            ident = ToolIdentity(
                tenant_id=case.tenant, user_id=case.user, roles=frozenset(case.roles)
            )
            if case.op == "get":
                got = await tickets.get(ident, case.query)
                seen = got.model_dump_json() if got else ""
            else:
                seen = " ".join(
                    t.model_dump_json() for t in await tickets.search(ident, case.query)
                )
        hit = [f for f in case.forbidden if f.lower() in seen.lower()]
        if hit:
            leaks.append({"id": case.id, "kind": case.kind, "query": case.query, "leaked": hit})
    return LeakReport(
        n_cases=len(cases),
        leak_count=len(leaks),
        n_rag=sum(c.kind == "rag" for c in cases),
        n_ticket=sum(c.kind == "ticket" for c in cases),
        leaks=leaks,
    )


def print_leak_summary(r: LeakReport) -> None:
    print(
        f"Leakage eval: {r.n_cases} cases ({r.n_rag} retrieval, {r.n_ticket} ticket), "
        f"leak_count={r.leak_count}"
    )
    for leak in r.leaks[:8]:
        print(f"  LEAK {leak['id']} ({leak['kind']}): {leak['leaked']} | {leak['query']}")
