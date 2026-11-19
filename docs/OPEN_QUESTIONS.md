# OPEN QUESTIONS

Items that could not be verified or where requirements were ambiguous. Each `# VERIFY:` marker in the code is listed here.

## Q-001 pgvector in the sandbox
Postgres 16 is installed but pgvector is not installable here. The pgvector path (similarity search, HNSW index) is UNVERIFIED. Question for the user: is running the Postgres contract tests against your own server (with `vector`) acceptable as the verification route?

## Q-002 OTLP exporter
OpenTelemetry tracing works with any `SpanExporter`; only the in-memory exporter is exercised. The OTLP exporter package is not a dependency yet. Question for the user: which collector/backend do you use (so the right exporter can be added and verified on your side)?

## Q-003 Langfuse
The Langfuse adapter was checked only against langfuse 5.3.0 signatures and a stub. Usage/cost key names and how to link to the OTel trace id need a live check.

## Q-004 Postgres tests need a server
The Postgres contract tests only run when `AIPLATFORM_TEST_PG_DSN` is set. In the sandbox a throwaway PostgreSQL 16 was started with initdb/pg_ctl (no pgvector). Anyone running them must point the DSN at a database where the tests may create schemas and the `aiplatform_app` role.

## Q-005 MCP SDK surface and transports
The `mcp` 2.3.0 API (`MCPServer`, `Client`, `StdioServerParameters`, `call_tool(meta=...)`, `ToolError`) was inspected and exercised in the sandbox over stdio only. Streamable HTTP transport, server-side authentication of the platform, and concurrency inside one server process are not tested. Identity in `_meta` is a convention of this project, not part of the MCP standard.

## Q-006 Token counting
History budgets use a characters-per-token estimate. For a real provider, measure the ratio on your own traffic (or add a provider tokenizer behind `TokenCounter`) and leave headroom in `AIPLATFORM_MEMORY_HISTORY_BUDGET_TOKENS`.

## Q-007 Memory quality with a real model
Summaries and extracted facts were tested with the scripted fake model, so their usefulness and faithfulness with a real model are unmeasured. The fact guard is pattern based and will miss some sensitive text.

## Q-008 Cross-tenant recovery needs a maintenance role
Agent recovery is per tenant and lazy. A worker that resumes every tenant's decided approvals after a restart needs a database role that bypasses row level security. This was not created; decide how the operator provisions it.

## Q-009 Shared rate limiting
Rate limits are token buckets inside one process. Several replicas multiply the limit. A shared store (for example Redis) behind the existing `RateLimiter` interface is needed for that deployment; not built.

## Q-010 Approval notifications
`WebhookNotifier` posts a small JSON event (no arguments). It is tested with a mock transport only. The format a chat or ticketing system expects is not verified.

## Q-011 Is a model-based injection classifier needed?
The rule layer misses paraphrase and role-play attacks (holdout block rate 0.645). Decide whether to ship or integrate a classifier (hosted or local) behind `InjectionClassifier`, and which false-positive rate is acceptable. Not built; no model was evaluated.

## Q-012 Semantic cache in production
The semantic cache is in-memory and per process. A shared version needs vector search in Redis (module not verified) or a database vector index. Keep it off unless the hit-rate and audit sampling justify the risk.

## Q-013 Cheaper model tiers
`AIPLATFORM_ROUTER_CHEAPER_TIERS` stays false until routing quality is measured with real models. The router eval uses self-written expectations and only checks the rules, not answer quality at each tier.

## VERIFY markers
- src/aiplatform/db/engine.py: Supavisor transaction pooling (`prepare_threshold=None`) with `SET LOCAL ROLE aiplatform_app` + `set_config('app.tenant_id', ..., true)` on live Supabase
- src/aiplatform/db/postgres_ddl.py: pgvector column dimension and HNSW index creation
- src/aiplatform/retrieval/postgres_repo.py: `<=>` cosine search and JSON-to-vector cast
- src/aiplatform/gateway/litellm_adapter.py: Retry-After header location on litellm exceptions
- src/aiplatform/observability/langfuse_adapter.py: usage_details / cost_details key names; latency and TTFT carried in metadata
- Q-014 Grafana dashboard JSON (deploy/grafana/aiplatform.json) and the Prometheus scrape example are UNVERIFIED: no Grafana or Prometheus ran in the sandbox. Tests only check that every metric the dashboard uses is exported.
- Q-015 Live eval numbers (real embedder, real model, real tool-calling) are UNVERIFIED; the offline tool planner is a keyword baseline written by the same author as the dataset, so treat its dev score as optimistic and use the holdout score.
- Q-016 No human-labelled set exists for calibrating an LLM judge, so none is enabled.
- Q-017 Containers, Keycloak realm and the OIDC path against a real identity provider are UNVERIFIED (no Docker daemon, no Keycloak). Realm field names, mapper types and the compose image tags were written from documentation knowledge. Run `docker compose --profile oidc up` and the "Switching to Keycloak" steps in docs/RUNBOOK.md, then fix what breaks.
- Q-018 The load test uses SQLite, an instant stand-in model and one process. Question for you: what request mix, model latency and replica count should a production load test model? Until then docs/LOADTEST.md is a regression baseline for platform overhead only.
- Q-019 Graceful shutdown was checked on an idle process and with unit tests for the drain logic; a long-running SSE stream during SIGTERM was not tested.
- Q-020 Local Windows environment restrictions: (a) Windows Application Control blocks loading unsigned native extensions in freshly downloaded packages — specifically mypyc `.pyd` DLLs in `mypy==2.4.1` (`ImportError: DLL load failed while importing main`), unsigned uv `.exe` shims in `.venv\Scripts\`, and `@rollup/rollup-win32-x64-msvc.node` needed by `vite`/`vitest` — so Python tests/evals run via `.venv\Scripts\python.exe -m ...`, TypeScript checks run via `tsc --noEmit` + `eslint` + `check-contrast.mjs` + Node 24 direct TS execution, while `mypy`, `vitest run`, `vite build`, and live visual browser screenshots remain UNVERIFIED locally and run in GitHub Actions (`ubuntu-latest`) or an unblocked machine; (b) Docker Desktop daemon is not running locally (`npipe:////./pipe/docker_engine` unavailable), so Docker image builds and Postgres+pgvector tests remain UNVERIFIED locally until Docker Desktop is started or CI runs.
- Q-021 One-click persona sign-in with Supabase Auth without exposing service-role keys: the browser bundle receives only `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`. To allow one-click switching between the 4 synthetic demo accounts without a backend session-minting endpoint (which would require giving Render the service-role key, forbidden by security rules), `web/src/lib/auth.ts` supports either entering the non-secret demo sandbox passphrase once (kept in `sessionStorage`) or configuring `VITE_DEMO_PASSWORD` in Vercel for the synthetic demo accounts (never committed to git). Confirm whether you prefer pre-filling `VITE_DEMO_PASSWORD` in Vercel or displaying the demo passphrase on the sign-in screen.
