# STATUS

Single source of truth. Tick a task and commit in the same step.

- Current milestone: Live deployment — M7 (Documentation for recruiters)
- Next action: M7.1 Restructure `README.md`, write `docs/CASE_STUDY.md` and `docs/LESSONS.md`, update `docs/THREAT_MODEL.md`, add repo polish checklist

## Live deployment

### M0: Baseline and hygiene
- [x] Confirm clean working tree, tag `pre-live-deploy`, create branch `live-deploy`
- [x] Verify hygiene: confirm Kai PDF and `.env` are untracked/gitignored and README changes are committed
- [x] Add `SECURITY.md`
- [x] Update `docs/PLAN.md` and add `Live deployment` checklist to `docs/STATUS.md`
- [x] Run baseline checks (`ruff`, `mypy`, `pytest`, offline eval gate) and record in `docs/VERIFICATION.md`

### M1: Backend hardening
- [x] CORS allow-list from settings (validated at startup, no wildcard in prod, no cookies) + tests
- [x] Proxy-aware headers (trusted proxy only), security headers, request-size limit + tests
- [x] DB engine options (pool size, overflow, recycle, connect timeout, SSL, pooler mode disabling prepared statements in transaction mode) + docs & tests
- [x] `cli init-db` (idempotent) + generated `supabase/migrations/0001_init.sql` + DDL match test + embedding_dim mismatch fail-fast + role grant
- [x] Data API lockdown (`REVOKE` on `anon`/`authenticated`) + `scripts/check_supabase_security.py` + tests
- [x] Wire `SqlQuotaStore` and implement `SqlUsageRecorder` for persistence across restarts (keep in-memory for dev) + tests
- [x] Demo safety: `demo_paused` switch, demo quotas, output token cap, short retention, `GET /v1/public/config` + tests

### M2: Identity and demo data
- [x] `supabase/migrations/0002_auth_hook.sql` (`profiles` table + custom access-token hook) + OIDC config & docs
- [x] Supabase-shaped JWT tests (locally generated asymmetric keys, issuer/audience/claims)
- [x] `scripts/seed_supabase_demo.py` (idempotent, local, 4 personas + probe user, reads service-role key from env) + tests
- [x] Idempotent `cli seed-demo` for Postgres + admin-only `POST /v1/admin/demo/reset` scoped to demo tenant + tests

### M3: Real model path and measured metrics
- [x] LiteLLM wiring for 3 chat tiers, fallbacks, embeddings + price-table template with placeholders
- [x] `make eval-live` target writing `evals/reports/live/<date>.json` (unexecuted live; tested against fake)
- [x] `request_metrics` table + bounded async writer (drops under overload, counts drops) + persona-derived traffic source
- [x] `GET /v1/public/stats` (no auth, rate limited, ~60s cache, 24h & 7d windows, sample sizes, empty state, no PII) + tests
- [x] `GET /v1/public/evals` (serves committed live eval reports + negative-control results) + tests

### M4: Frontend (`web/`)
- [x] Read installed design/web skills and write `docs/DESIGN.md` (palette, type, wireframes, anti-tells review)
- [x] Scaffold `web/` (Vite, React, TS strict, React Router, supabase-js, CSS design tokens, `fetch` SSE reader)
- [x] Screen 1: Assistant (persona switcher, streaming, numbered citations, stop, retract/degraded/IDK/error handling, redaction bar)
- [x] Screen 2: Approvals and runs (timeline, tool call + argument hash, pending approvals, refused self-approval)
- [x] Screen 3: Trust console (one-click red-team runner with audit entries + 3-persona role-diff view)
- [x] Screen 4: Live metrics and evals (from public endpoints, provenance, negative control, honest n=0 empty state)
- [x] Screen 5: Architecture (12 layers from one data file linking to code, tests, VERIFICATION)
- [x] Required states (cold-start waking with progress/retry, demo paused, quota reached, signed out) + a11y + AA contrast script + 360 px responsive
- [x] Frontend verification (`tsc --noEmit`, `eslint`, AA contrast, Node 24 logic check VERIFIED; `vitest`/`vite build`/browser screenshots marked UNVERIFIED locally due to Windows App Control on Rollup `.node` — see Q-020)

### M5: Deployment config and CI/CD
- [x] `render.yaml` (native Python, pinned version, frozen uv, uvicorn on `$PORT` with proxy headers, `/healthz`, CI deploy hook)
- [x] `web/vercel.json` (SPA rewrite + strict CSP for API and Supabase origins)
- [x] GitHub Actions: `ci.yml`, `deploy.yml`, `keepwarm.yml`, `probe.yml` (YAML validated; marked UNVERIFIED until run on GitHub)
- [x] `docs/DEPLOY.md` (exact ordered manual steps, env tables, spend limit, rollback, job-search push checklist)

### M6: Live verification kit
- [x] `scripts/smoke_live.py` + local tests
- [x] `scripts/loadtest_live.py` + local tests
- [x] `scripts/render_readme_metrics.py` + local tests
- [x] `docs/LIVE_VERIFICATION.md` (every UNVERIFIED item, command, recording location)

### M7: Documentation for recruiters
- [ ] Restructure `README.md` (live URL placeholders, 3-sentence pitch, 60s tour, generated metrics block, screenshots, honest limitations)
- [ ] Write `docs/CASE_STUDY.md` and `docs/LESSONS.md`
- [ ] Add new `docs/THREAT_MODEL.md` rows mapped to passing tests (doc-consistency test passes)
- [ ] Add repo polish checklist (description, topics, pinned repo, v1.0.0 release notes)

### M8: Final checks
- [ ] Run full verification (`ruff`, `mypy`/CI note, `pytest`, offline eval gate, web checks, local secret scan)
- [ ] Confirm clean `git status` and commit history; write final report

## Milestone 0: Scaffold, layers 01 and 02
- [x] git init, repo directory layout
- [x] Postgres + pgvector install probe (result: Postgres 16 present, pgvector NOT installable; see DECISIONS.md)
- [x] docs/PLAN.md
- [x] pyproject.toml with exact pins, lock file, .gitignore, .env.example
- [x] Makefile (check, lint, type, test, eval) and GitHub Actions workflow (UNVERIFIED)
- [x] Typed settings (config) validated at startup
- [x] LLMClient interface, normalized types, FakeLLMProvider
- [x] LiteLLM adapter (live, UNVERIFIED) after reading installed source
- [x] Adapter contract-test harness (LLM contract tests on fake)
- [x] Layer 02: versioned prompts, sandboxed Jinja2, layered composition, hardening block, hash recording
- [x] Prompt snapshot tests and user-text-cannot-alter-system-layer test
- [x] Non-streaming chat endpoint (FastAPI) through the fake provider
- [x] docs skeleton: DECISIONS, VERIFICATION, OPEN_QUESTIONS, THREAT_MODEL, RUNBOOK
- [x] scripts/make_zip.sh and scripts/verify_zip.sh
- [x] make check passes; milestone commit; WIP copy

## Milestone 1: Streaming and basic observability
- [x] SSE endpoint with typed events, heartbeats
- [x] Cancellation on disconnect, backpressure, persist final message
- [x] Output guardrail modes: buffered and sliding_window with retract
- [x] OTel spans (in-memory exporter), structured JSON logs with redaction
- [x] Usage and cost accounting from config price table
- [x] Langfuse adapter (UNVERIFIED)
- [x] Minimal static chat page
- [x] Tests: disconnect, mid-stream failure, retract flow, event ordering
- [x] make check; milestone commit; WIP copy

## Milestone 2: Knowledge (RAG) and eval harness v1
- [x] Repository interface and SQLite adapter (25 contract tests pass)
- [x] Postgres adapter (RLS, tsvector verified; pgvector path UNVERIFIED)
- [x] Ingestion: connector, parsers, chunker, poisoned-doc scan, idempotent re-ingest, deletion propagation, job status (service only; HTTP admin endpoint comes in Milestone 7)
- [x] Hybrid retrieval with RRF, ACL inside the query, threshold, reranker interface
- [x] Answering with numbered citations and "I don't know" path
- [x] Sample corpus and RAG eval dataset (>= 40 questions)
- [x] Eval runner v1: recall@k, correctness
- [x] ACL leak security test on every runnable adapter
- [x] make check; milestone commit; WIP copy

## Milestone 3: Context and tools
- [x] Short-term memory: token-budget trimming, rolling summaries
- [x] Long-term memory: scoped facts, provenance, list/edit/hard-delete, retention
- [x] Tickets MCP server (read tools first), tested over stdio
- [x] Tool registry, manifests, schema validation, timeouts, output limits, unregistered-tool rejection
- [x] Memory isolation, tool contract, schema-violation tests
- [x] make check; milestone commit; WIP copy

## Milestone 4: Identity and control
- [x] JWT/OIDC validation (JWKS cache, rotation, alg allowlist), claim-to-role mapping
- [x] PolicyEngine (deny by default, YAML), rate limits and quotas
- [x] Write and destructive tickets tools enabled
- [x] Agent loop state machine, persisted runs and steps
- [x] Approval gate: arguments hash, expiry, reminders, audit, resume
- [x] Permission matrix, token rejection, approval lifecycle, restart-resume tests
- [x] make check; milestone commit; WIP copy

## Milestone 5: Safety and routing
- [x] Input guardrails (PII, injection heuristics, classifier interface, banned topics, length)
- [x] Output guardrails (leakage, citations, schema) and tool-argument guardrails
- [x] safety.jsonl attack corpus and benign set; block rate and false-positive rate
- [x] Exact cache, optional semantic cache (off by default)
- [x] Router v1, decisions logged
- [x] Cache isolation and router determinism tests
- [x] make check; milestone commit; WIP copy

## Milestone 6: Resilience and evals
- [x] Retry/backoff/jitter, Retry-After, circuit breaker, fallback chain
- [x] Degraded modes, no splicing after first token
- [x] Fault-injection tests via FakeLLMProvider
- [x] Prometheus metrics, audit log, Grafana dashboard JSON (UNVERIFIED)
- [x] Eval datasets (tools, safety, permission leakage), thresholds.yaml, baselines, CI gate
- [x] Regression gate demonstrably fails on a deliberately broken prompt
- [x] make check; milestone commit; WIP copy

## Milestone 7: Hardening and final delivery
- [x] Admin API, budget caps, retention/delete-user-data (tests: tests/integration/test_admin_api.py)
- [x] Health/readiness, graceful shutdown, production bootstrap + CLI + demo provider
- [x] Threat-model tests (tests/security/test_threat_model.py, rows 1-8 TESTED) + doc consistency test
- [x] Load test on dev adapters (scripts/loadtest.py, docs/LOADTEST.md; labeled not production)
- [x] README with quickstart, RUNBOOK, demo script (scripts/demo.sh, docs/DEMO.md), LICENSE (Apache-2.0), CONTRIBUTING
- [x] Dockerfile, docker-compose.yml, Keycloak realm (written; compose config validated; images never built: UNVERIFIED)
- [x] Final ruff, mypy, pytest (make check 606 passed; PG+Redis run 665 passed)
- [x] Build zip; verify zip in fresh venv (scripts/verify_zip.sh OK; quickstart from the zip works)
- [x] present_files once; final report

## Known gaps
- Containers, Keycloak realm, Grafana/Prometheus rendering and the GitHub Actions workflow are UNVERIFIED (OPEN_QUESTIONS Q-014, Q-017). OTLP export and the Langfuse extra are not wired.
- The `demo` model is a keyword stand-in; real answer quality, real embeddings and live provider behaviour (retries, breakers, fallbacks) are unmeasured (Q-015).
- Load numbers are from dev adapters only (docs/LOADTEST.md). Graceful drain was not tested with a long stream in flight (Q-019).
- User-data deletion keeps tickets and audit rows by design (D-046); audit retention is left to the operator.
- pgvector cannot be installed in the sandbox; Postgres + pgvector adapter is UNVERIFIED (see OPEN_QUESTIONS.md).
- RAG: offline eval gate is 30% false refusals with the hash embedder (see VERIFICATION.md); streaming citation validity is now enforced by the output guard (Milestone 5).
- Tools: called only by the agent endpoint (`POST /v1/agent/runs`), which is non-streaming; `/v1/chat` and `/v1/chat/stream` never call tools. A streaming agent is not built.
- Agent recovery runs lazily per tenant (on run/approval reads); a global sweep across tenants needs a maintenance database role (OPEN_QUESTIONS Q-008).
- Rate limiting is per process (no Redis adapter built); a multi-replica deployment needs a shared limiter (OPEN_QUESTIONS Q-009). Daily token quota can overshoot by one request.
- Approval webhook notifier is tested with a mock transport only (UNVERIFIED against a real receiver).
- Memory: automatic fact extraction is off by default; summaries and extraction are verified only with the scripted fake model.
- Guardrails are heuristics plus policy: dev-corpus block rate 0.898, holdout 0.645, false positives 0/129 (VERIFICATION.md). Paraphrased and role-play attacks pass the input layer; the controls that still hold are role policy, argument guards and human approval. A model-based classifier can be plugged in (`InjectionClassifier`) but none is shipped.
- Presidio PII adapter exists but is UNVERIFIED (package not installed). Structured-output (schema) validation is implemented in the output suite but no endpoint requests a schema yet.
- Agent endpoint output is checked for secrets, PII and system-prompt leakage but not for citation validity; RAG context is fenced and scanned at ingestion, not re-scanned per query.
- Caches: used by `/v1/chat` only (not streaming, not the agent). Semantic cache is in-memory and per process. Cheaper model tiers are shadow-only until `AIPLATFORM_ROUTER_CHEAPER_TIERS=true`.
- A blocked or escalated input never creates an agent run, so `GET /v1/agent/runs/{id}` returns 404 for it.
