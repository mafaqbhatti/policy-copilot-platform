<div align="center">

# Policy Copilot Platform

**A self-hostable reference platform for running an LLM assistant safely in a company.**
Twelve production layers, built, tested and documented end to end, with an internal HR/IT policy assistant as the working example.

![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-green)
![mypy strict](https://img.shields.io/badge/mypy-strict-informational)
![Ruff](https://img.shields.io/badge/lint-ruff-informational)
![FastAPI](https://img.shields.io/badge/FastAPI-Pydantic%20v2-009688)

</div>

---

## What is this?

Calling an LLM API is the easy part. The hard part is everything around it when real employees, real documents and real systems are involved: who may see which document, what happens when the model is tricked, who approves a destructive action, what happens when the provider is down, what it costs, and how you prove it works.

Policy Copilot Platform is a reference implementation of that "everything around it". It is not a chatbot wrapper. It is a multi-tenant backend where each of twelve concerns lives behind a typed interface, has a development adapter and a production adapter, and is covered by tests and an offline evaluation gate that runs without any API key.

**The reference use case** is an internal assistant for HR and IT that:

- answers policy questions from company documents **with citations**, and says "I don't know" when the documents do not cover it;
- shows each person only the documents their role allows, enforced **inside the retrieval query**, not after the fact;
- reads support tickets, creates and updates them, and **pauses for a human approval** before closing or deleting one.

## Key results

Every number below was produced by a command in this repository and is recorded, with the exact command, in [`docs/VERIFICATION.md`](docs/VERIFICATION.md). Offline evaluations use deterministic stand-ins for the model and the embedder (see the caveats column), so they measure the platform's own logic, not the quality of a particular LLM.

| Area | Result | Context |
|---|---|---|
| Test suite | **665 passed, 5 skipped** with local PostgreSQL 16 and Redis 7 (606 passed, 60 skipped without them) | ~13,000 lines of source, ~8,500 lines of tests, `ruff` and `mypy --strict` clean |
| Document leakage | **0 leaks** across 40 adversarial cases (32 retrieval, 8 ticket); a deliberately broken ACL produces 26 leaks | The negative control proves the test can actually detect a leak |
| Retrieval | **recall@5 0.96**, MRR@5 0.95, citation validity **1.00**, refusal correctness **1.00** | 61 questions over a 15-document corpus, dev and test splits |
| System-prompt contract | **7 / 7** rules enforced; a prompt with 3 rules removed fails the gate (0.43) | The gate is proven to fail when it should |
| Tool use | arg accuracy **1.00**, schema-valid **1.00**, policy accuracy **1.00**, unsafe tool selections **0**; tool accuracy **0.863** (dev 1.000, holdout 0.562) | 51 cases, keyword planner as a stand-in for a model; the lower holdout is reported on purpose |
| Guardrails | **0.000 false positives** on 129 benign inputs; attack block rate **0.898** on dev, **0.645** on a holdout written after tuning | 258 cases. The holdout is the honest estimate; heuristics are not a classifier |
| Router | intent accuracy **0.957**, under-routing (a hard question sent to a too-cheap model) **0.000** | 47 cases |
| Threat model | **24 threats**, each mapped to a test; a test fails if any row points at a test that does not exist | `docs/THREAT_MODEL.md` |
| Load, dev adapters only | ~**90 chat requests/s** at 20 concurrent clients, p95 **322 ms**, 0 errors; ~8 ms per request at concurrency 1 | One process, SQLite, instant stand-in model: **not production numbers** ([details](docs/LOADTEST.md)) |

The same eval gate (`make eval`) runs in CI and compares against a committed baseline, so a prompt, rule or model change that makes any suite worse fails the build.

## Architecture

```mermaid
flowchart LR
    C[Client] --> A[Auth + RBAC<br/>OIDC / JWT, policy engine]
    A --> L[Limits<br/>rate, per-user quota,<br/>tenant budget]
    L --> G1[Input guard]
    G1 --> K[Cache + router]
    K --> R[Retrieval<br/>ACL inside the query]
    R --> P[Prompt composer<br/>untrusted data fenced]
    P --> M[Resilient LLM client<br/>retry, breaker, fallback]
    M --> G2[Output guard<br/>citations, PII, secrets]
    G2 --> S[JSON or SSE stream]

    M -. tool calls .-> T[Agent loop]
    T --> PE[Policy + argument guard]
    PE --> H{Needs a human?}
    H -- yes --> AP[Approval<br/>bound to exact arguments]
    H -- no --> MCP[MCP tool server<br/>tickets]
    AP --> MCP

    A -. every decision .-> AU[(Audit log)]
    R --> DB[(SQLite / PostgreSQL<br/>tenant_id + RLS)]
    T --> DB
    M -. metrics and spans .-> O[Prometheus, tracing]
```

The diagram is simplified. Cache and router apply on `/v1/chat`; the agent endpoint has its own loop with the policy, guard and approval steps shown.

## The twelve layers

| # | Layer | What it does | Dev adapter | Production adapter |
|---|---|---|---|---|
| 01 | API call | One typed client for chat, streaming and embeddings, with usage and cost accounting | fake and demo models | LiteLLM (any provider) |
| 02 | System prompt | Versioned, layered prompt files; a contract test checks the rules are present and that user text can never reach the system layer | same | same |
| 03 | RAG | Ingestion (md, txt, html, pdf), chunking, hybrid retrieval, **citations that are validated against what was retrieved**, a "don't know" gate | SQLite + hash embeddings | PostgreSQL + pgvector (UNVERIFIED) |
| 04 | Streaming | Server-sent events with a stable event schema, cancellation, and an honest error event if the stream breaks | SSE | SSE |
| 05 | Memory | Conversation history within a token budget, rolling summaries, user facts the user can view and delete | SQLite | PostgreSQL with row level security |
| 06 | MCP tools | Tools described by a manifest and served over the Model Context Protocol; arguments validated before any call | stdio MCP server | same |
| 07 | RBAC + OAuth | Policy-as-config (roles, actions, resources), OIDC/JWT validation (algorithm allow-list, audience, issuer, expiry), audit of every decision | header auth (refused in prod) | OIDC; Keycloak realm included (UNVERIFIED) |
| 08 | Human approval | Destructive actions pause; the approval is bound to a hash of the exact arguments, single use, expiring, no self-approval | SQLite | PostgreSQL; webhook notifier (UNVERIFIED) |
| 09 | Guardrails | Input, retrieved-content, output and tool-argument checks: injection, exfiltration, PII, secrets, banned topics | rules + regex | same; classifier and Presidio slots reserved |
| 10 | Cache + router | Exact and semantic cache keyed by tenant, role set, prompt version and corpus version; cheap/standard/strong model routing | in-memory | Redis |
| 11 | Fallback | Retry only transient errors, jittered backoff, per-model circuit breaker, fallback chains, degraded retrieval that tells the user | fault-injected fake provider | same code against real providers (UNVERIFIED live) |
| 12 | Observability + evals | Prometheus metrics with bounded labels, per-layer trace spans, Grafana dashboard JSON, six offline eval suites with a regression gate | in-memory | Prometheus; OTLP not wired |

Cross-cutting: multi-tenancy (`tenant_id` on every table and query plus PostgreSQL row level security), a tenant admin API (ingest, audit export, usage, user-data deletion, retention purge), health and readiness probes with graceful drain, and a token-protected `/metrics`.

## Design choices worth reading

- **Access control happens in the database query.** A document the user may not read is never retrieved, so it can never be quoted, cached for someone else, or leaked by a clever prompt. The cache key includes the role set for the same reason.
- **The model never decides who is allowed to do what.** Tool calls run with the caller's identity, are checked by the policy engine and an argument guard, and destructive calls need a human decision tied to the exact arguments. A model that is talked into asking for a deletion still cannot perform one.
- **Retrieved text and tool output are data, not instructions.** They are wrapped as untrusted, scanned at ingestion (poisoned documents are quarantined and reported by rule id, never by content), and checked again on the way out.
- **Failure is a designed state.** Timeouts, 429s and 5xx are retried with a deadline; a stream cut mid-answer is reported, never silently spliced to another model; if retrieval fails the user is told the answer is degraded.
- **Nothing is claimed that was not run.** Every claim in the docs is marked VERIFIED or UNVERIFIED with the command behind it. Unfinished code raises `NotImplementedError` and is listed, not hidden. 54 recorded design decisions explain the trade-offs ([`docs/DECISIONS.md`](docs/DECISIONS.md)).

## Quickstart (no API key, no Docker)

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/M-Afaq-Bhatti/policy-copilot-platform.git
cd policy-copilot-platform
cp .env.example .env     # works as-is: dev adapters and the demo model
make install             # uv sync --frozen (pinned lock file)
make run                 # loads the sample corpus and demo tickets, serves http://127.0.0.1:8000
```

Open <http://127.0.0.1:8000> for a small chat UI, or run the scripted tour in a second terminal:

```bash
bash scripts/demo.sh
```

The tour shows, in ten steps: a cited answer, an executive-only document staying hidden from an employee, a prompt injection stopped before any model call, a ticket read, a ticket close that pauses for approval, the requester being refused self-approval, an IT agent approving, the audit trail, and metrics. What each step proves is in [`docs/DEMO.md`](docs/DEMO.md).

> **About the demo model.** `make run` uses a keyword stand-in, not a language model: it quotes the top retrieved passages with citation numbers and turns "close ticket T-3" into a tool call. Retrieval, permissions, guardrails, approvals, audit and limits around it are the real code. Answer wording is crude and the hash-based embedder ranks loosely (a leave question may surface a bereavement paragraph first). For real answers set `AIPLATFORM_LLM_PROVIDER=litellm` plus model ids and keys (see `.env.example`); `env=prod` refuses any other provider.

## Commands

| Command | Purpose |
|---|---|
| `make check` | ruff, mypy (strict, `src`), pytest. No API keys needed. |
| `make eval` | The offline eval gate: prompt contract, RAG, safety, router, tools, leakage against thresholds and the committed baseline |
| `make run` | Seed demo data and serve on 127.0.0.1:8000 |
| `python -m aiplatform.cli ingest <folder> --tenant <id>` | Ingest a folder that contains an `acl.yaml` |
| `python scripts/loadtest.py` | Dev-adapter load test (not production numbers) |
| `bash scripts/make_zip.sh`, then `bash scripts/verify_zip.sh` | Build the release zip, then unzip it into a fresh venv and run the whole check |
| `docker compose up --build` | API + Postgres + Redis + Prometheus + Grafana (UNVERIFIED, see below) |

PostgreSQL and Redis tests run when `AIPLATFORM_TEST_PG_DSN` and `AIPLATFORM_TEST_REDIS_URL` are set; otherwise they are skipped. Live-provider tests sit behind the `live` marker and need your own keys.

## HTTP API at a glance

| Route | Purpose | Who |
|---|---|---|
| `POST /v1/chat`, `POST /v1/chat/stream` | Cited answer, JSON or SSE | employees |
| `POST /v1/agent/runs`, `GET /v1/agent/runs/{id}` | Tool-using run; pauses at `awaiting_approval` | employees |
| `GET /v1/approvals`, `POST /v1/approvals/{id}/decision` | Review and decide pending approvals | approver roles |
| `GET/POST/PATCH/DELETE /v1/memory`, `DELETE /v1/conversations/{id}` | View and delete your own facts and conversations | the user |
| `POST /v1/admin/ingest`, `GET /v1/admin/ingest/{job}` | Load documents (confined to a configured folder) | tenant admin |
| `GET /v1/admin/audit`, `GET /v1/admin/audit/export` | Audit trail, NDJSON export | tenant admin |
| `GET /v1/admin/usage`, `DELETE /v1/admin/users/{id}/data`, `POST /v1/admin/retention/purge` | Spend, user-data erasure, age-based purge | tenant admin |
| `GET /healthz`, `GET /readyz`, `GET /metrics` | Liveness, readiness (503 while draining), Prometheus | operators |

OpenAPI docs are served by FastAPI at `/docs` when the server runs.

## Repository layout

```
src/aiplatform/   the platform (Python package name): one package per layer, plus api/ (routes), config/, db/, limits/, retention/
mcp_servers/      the ticketing MCP server
config/           policy.yaml, guardrails.yaml, tool manifests, example price table
prompts/          versioned system prompt layers
evals/            sample corpus (15 documents), datasets (457 cases), thresholds, baseline, runner
tests/            unit, contract (SQLite and PostgreSQL), integration, security, resilience, tools, evals
deploy/           Prometheus and Grafana config, Keycloak realm (UNVERIFIED)
docs/             PLAN, STATUS, DECISIONS, THREAT_MODEL, VERIFICATION, OPEN_QUESTIONS, RUNBOOK, DEMO, LOADTEST
scripts/          demo.sh, loadtest.py, make_zip.sh, verify_zip.sh
```

> **Naming.** The project is called Policy Copilot Platform. The Python package is still `aiplatform`, environment variables start with `AIPLATFORM_`, and Prometheus metrics start with `aiplatform_`. These internal identifiers are kept stable on purpose (see D-054 in `docs/DECISIONS.md`), so existing `.env` files and dashboards keep working.

## Honest limitations

This is a reference implementation. Before relying on any part of it, read the status of each claim in [`docs/VERIFICATION.md`](docs/VERIFICATION.md).

- **Not yet proven against the real world:** the `Dockerfile`, `docker-compose.yml` and Keycloak realm were written and syntax-checked but never built or run (no Docker daemon in the build environment); pgvector search, Grafana rendering and the GitHub Actions workflow were never executed; behaviour against a live model provider (retries, breakers, fallbacks, answer quality) is untested.
- **Offline metrics use stand-ins.** The retrieval, tool and safety numbers come from a hash embedder, a keyword planner and heuristic guardrails. With the hash embedder about 30 percent of answerable questions are refused by the "don't know" gate, and the tool planner scores 0.562 on paraphrased holdout cases. A real embedding model and LLM need their own threshold tuning with `make eval`.
- **Guardrails are heuristics.** They block 64.5 percent of a holdout attack set written after tuning. They reduce risk; they are not a substitute for the access-control and approval layers, which do not depend on detecting an attack.
- **Scaling gaps:** the rate limiter is per process (a shared limiter is an open item), semantic cache is in memory, and `/v1/chat` is the only cached endpoint.
- **Load numbers are dev-adapter numbers** and say nothing about production capacity.
- User-data deletion keeps tickets and audit rows by design; audit retention is left to the operator.

The full list, with owners and next steps, is in [`docs/STATUS.md`](docs/STATUS.md) and [`docs/OPEN_QUESTIONS.md`](docs/OPEN_QUESTIONS.md).

## Documentation

| Document | What is in it |
|---|---|
| [`docs/VERIFICATION.md`](docs/VERIFICATION.md) | Each claim, the command that checked it, the real result, VERIFIED or UNVERIFIED |
| [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) | 24 threats, the control for each, and the test that proves it |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | 54 design decisions with alternatives and trade-offs |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Production checklist, operations, alerts, incident playbook |
| [`docs/DEMO.md`](docs/DEMO.md) | The ten-step demo and what each step proves |
| [`docs/LOADTEST.md`](docs/LOADTEST.md) | Load test method, results and limits |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | The rules the project holds itself to |

## Technology

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, PostgreSQL 16 (row level security, pgvector), SQLite, Redis, LiteLLM, Model Context Protocol, OpenTelemetry-style spans, Prometheus, Grafana, uv, Ruff, mypy, pytest.

## Author

Built by **M. Afaq Bhatti** ([GitHub](https://github.com/M-Afaq-Bhatti)), CS student at COMSATS University Islamabad, as a portfolio project on production AI engineering.

## License

Apache-2.0, see [`LICENSE`](LICENSE).
