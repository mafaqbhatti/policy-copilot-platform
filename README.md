# aiplatform

An open-source, self-hostable reference platform for running a production LLM assistant safely.
It implements twelve layers behind typed interfaces, with a dev adapter and a production adapter for
each, and ships with a reference use case: an **internal HR/IT policy assistant** that answers from
company documents with citations and uses ticketing tools (read; create/update; close/delete only
after a human approves).

It is a reference implementation, not a product. Read `docs/VERIFICATION.md` to see exactly what was
run and what was not before you rely on any part of it.

## Quickstart (no API key, no Docker)

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
unzip aiplatform.zip && cd aiplatform
cp .env.example .env          # works as-is: dev adapters and the demo model
make install                  # uv sync --frozen (pinned lock)
make run                      # loads the sample corpus + 3 demo tickets, serves http://127.0.0.1:8000
```

Then open <http://127.0.0.1:8000> (small chat UI), or run the scripted tour in another terminal:

```bash
bash scripts/demo.sh          # see docs/DEMO.md for what each step proves
```

`make run` uses the **`demo` model**: a keyword stand-in that quotes the top retrieved passages with
their citation numbers and turns "close ticket T-3" into a tool call. It is not a language model and
its answers are not good prose. Everything around it (retrieval and ACLs, prompt layering, guardrails,
policy, approvals, audit, limits, metrics) is the real code. For real answers set
`AIPLATFORM_LLM_PROVIDER=litellm` and the model ids and keys described in `.env.example`
(`env=prod` refuses any provider other than `litellm`).

The sample corpus is retrieved with a hash-based embedder, so ranking is crude (a leave question may
surface the bereavement paragraph first). Use a real embedding model for real retrieval quality.

## The twelve layers

| # | Layer | Where | Dev adapter | Production adapter |
|---|---|---|---|---|
| 01 | API call | `gateway/` | fake and demo models | LiteLLM (provider-agnostic) |
| 02 | System prompt | `prompts/`, `prompts/*.md` | same | same (versioned files, contract tests) |
| 03 | RAG with citations | `retrieval/` | SQLite + hash embeddings | PostgreSQL + pgvector (UNVERIFIED) |
| 04 | Streaming | `api/stream_route.py`, `api/sse.py` | SSE | SSE |
| 05 | Memory | `memory/` | SQLite | PostgreSQL with RLS |
| 06 | MCP tools | `tools/`, `mcp_servers/`, `tickets/` | stdio MCP server | same |
| 07 | RBAC + OAuth | `policy/`, `auth/` | header auth (refused in prod) | OIDC/JWT validation (Keycloak realm UNVERIFIED) |
| 08 | Human approval | `agent/approvals.py` | SQLite | PostgreSQL, webhook notifier (UNVERIFIED) |
| 09 | Guardrails | `guardrails/` | rules + regex PII | same; classifier and Presidio slots (not shipped / UNVERIFIED) |
| 10 | Cache + router | `cache/`, `router/` | in-memory | Redis |
| 11 | Fallback | `resilience/` | fake provider fault injection | same code against real providers (UNVERIFIED live) |
| 12 | Observability + evals | `observability/`, `evals/` | in-memory spans, Prometheus | OTLP/Langfuse (not wired / UNVERIFIED) |

Cross-cutting: multi-tenancy (`tenant_id` on every table and query, PostgreSQL row level security),
audit log, admin API (`/v1/admin/*`), per-user and per-tenant limits, retention and user-data
deletion, `/healthz`, `/readyz` and graceful drain.

## Layout

```
src/aiplatform/   the platform (one package per layer; api/ holds the HTTP routes)
mcp_servers/      the ticketing MCP server
config/           policy.yaml, guardrails.yaml, tool manifests, example price table
prompts/          versioned system prompt layers
evals/            corpus, datasets, thresholds, baseline, runner (`make eval`)
tests/            unit, contract, integration, security, resilience, tools, evals
deploy/           Prometheus, Grafana, Keycloak realm, (UNVERIFIED)
docs/             PLAN, STATUS, DECISIONS, THREAT_MODEL, VERIFICATION, OPEN_QUESTIONS, RUNBOOK, DEMO, LOADTEST
scripts/          demo.sh, loadtest.py, make_zip.sh, verify_zip.sh
```

## Everyday commands

| Command | What it does |
|---|---|
| `make check` | ruff, mypy (strict, `src`), pytest. No API keys needed. |
| `make eval` | offline eval gate: prompt contract, RAG, safety, router, tools, leakage vs. thresholds and baseline |
| `make run` | seed demo data and serve on 127.0.0.1:8000 |
| `python -m aiplatform.cli ingest <folder> --tenant <id>` | ingest a folder that contains an `acl.yaml` |
| `python scripts/loadtest.py` | dev-adapter load test (not production numbers) |
| `docker compose up` | api + Postgres + Redis + Keycloak + Prometheus + Grafana (UNVERIFIED, see `docs/RUNBOOK.md`) |

Postgres and Redis tests are skipped unless `AIPLATFORM_TEST_PG_DSN` / `AIPLATFORM_TEST_REDIS_URL` are set.
Live-provider tests are behind the `live` marker and need your own keys.

## Where to read next

- `docs/STATUS.md`: what is done, known gaps.
- `docs/VERIFICATION.md`: commands that were run, with real results, marked VERIFIED or UNVERIFIED.
- `docs/THREAT_MODEL.md`: 24 threats, each mapped to a test.
- `docs/DECISIONS.md`: why things are the way they are.
- `docs/OPEN_QUESTIONS.md`: things that could not be checked here and every `# VERIFY:` marker.
- `docs/RUNBOOK.md`: running, configuring and operating it.

License: Apache-2.0 (`LICENSE`).
