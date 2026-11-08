# PLAN

(Project name: Policy Copilot Platform, see D-054. Python package: `aiplatform`.)

## Scope restatement
Build an open-source, self-hostable reference platform for running a production LLM assistant safely, implementing 12 layers (API call, system prompt, RAG, streaming, memory, MCP tools, RBAC + OAuth, human approval, guardrails, cache + router, fallback, observability + evals).

Reference use case (drives all tests and evals): an internal company assistant that answers HR/IT policy questions from company documents with citations, and uses ticketing tools (read; create/update; close/delete with human approval).

Non-goals for v1: training or fine-tuning, polished UI, Kubernetes, multi-agent orchestration, voice or image input.

## Assumptions
- Work happens in the claude.ai sandbox: no Docker, no API keys, network only to package hosts.
- Dev adapters (SQLite, in-memory cache, local RSA keys + mock JWKS, in-memory OTel, regex PII) are used by tests and the quickstart. Production adapters (Postgres + pgvector, Redis, Keycloak/OIDC, Langfuse, Presidio, LiteLLM) are written behind the same interfaces and verified only where the sandbox allows.
- Model IDs, prices and limits come from config/env only.
- Package name is `aiplatform` (not `platform`).

## Sandbox probe results (Milestone 0)
- Python 3.12 is at /usr/bin/python3.12 (default python3 is 3.13); uv 0.11.32, git 2.43, make, gcc present.
- PostgreSQL 16.15 server and client binaries are installed under /usr/lib/postgresql/16/bin.
- pgvector: `apt-get install postgresql-16-pgvector` fails (package not found); a source build needs `postgresql-server-dev-16`, also not found. pgvector therefore cannot be installed. See DECISIONS.md and OPEN_QUESTIONS.md.

## Main risks
1. Scope is very large for the sandbox limits (300 s per bash call, possible resets): mitigate with small commits, STATUS.md ticking, WIP copies.
2. Unverifiable pieces (Docker, Keycloak, Langfuse, Grafana, GitHub Actions, live providers, pgvector): isolate behind interfaces, mark UNVERIFIED / `# VERIFY:`.
3. Library API drift (LiteLLM, MCP SDK, OpenTelemetry): read the installed source before use.
4. Security-critical logic (ACL in SQL, approval hash binding, JWT validation, cache keys) needs tests that actually attack it.

## Task checklist
The authoritative checklist lives in docs/STATUS.md.

---

## Live Deployment Plan (Vercel + Supabase + Render)

### Scope & Target Architecture
Turn the reference platform into a live, recruiter-ready portfolio deployment without rebuilding existing layers:
- **Frontend (`web/` on Vercel):** Vite + React + TypeScript strict + React Router + `@supabase/supabase-js`. Streams SSE via `fetch` + `ReadableStream` directly to Render (never proxied through Vercel).
- **Backend (Render native Python runtime):** FastAPI on `uvicorn --proxy-headers`, CORS allow-list, Bearer JWT validated against Supabase JWKS (asymmetric keys), persistent SQL quota & usage stores, bounded async `request_metrics` writer, public stats & evals endpoints.
- **Database & Auth (Supabase):** Pooled PostgreSQL with `pgvector`, RLS under `aiplatform_app`, Data API lockdown (`REVOKE` on `anon`/`authenticated`), and custom access-token hook injecting `tenant_id` and `roles`.
- **LLM Provider:** Real models via LiteLLM (`AIPLATFORM_LLM_PROVIDER=litellm`), three chat tiers + fallbacks + embeddings, budget-capped with cost estimates from a config price table.
- **CI/CD (GitHub Actions):** Checks, offline eval gate, web checks, Docker build, secret scan, dependency audit, Render deploy hook, keep-warm ping, and nightly probe.

### Live Deployment Assumptions
1. Local execution runs on Windows with Python 3.12 (`uv`), Node 24 (`npm`), and Playwright/browser available; Docker daemon is not running locally and Windows Application Control blocks mypyc `.pyd` DLLs in `mypy` locally, so Docker builds, pgvector contract tests, and `mypy` are verified in GitHub Actions (`ubuntu-latest`) or when Docker Desktop is started.
2. Live external provider actions (Vercel, Render, Supabase, GitHub, LLM API calls) are never executed by the agent; all scripts, migrations, configs, and verification harnesses are built and tested locally against fakes/SQLite and documented in `docs/DEPLOY.md` and `docs/LIVE_VERIFICATION.md`.
3. Render free tier spins down after 15 minutes (~60 s cold start) and has ephemeral disk; Supabase free tier pauses after ~7 days of inactivity and caps DB size at 500 MB. Persistent quotas/usage, cold-start UX, short retention, and keep-warm workflows are designed around these constraints.
4. Internal package and env identifiers stay `aiplatform` / `AIPLATFORM_` (D-054).

### Live Deployment Risks & Mitigations
1. **Quota & cost abuse on public demo:** Mitigate with persistent `SqlQuotaStore` and `SqlUsageRecorder`, low per-user and tenant daily quotas, output token cap, `AIPLATFORM_DEMO_PAUSED` maintenance switch, and hard provider spend limit documented in `docs/DEPLOY.md`.
2. **Supabase Data API exposure:** Mitigate by revoking `anon`/`authenticated` privileges on all app tables in `supabase/migrations/0001_init.sql` and verifying with `scripts/check_supabase_security.py`.
3. **Connection pooler / prepared-statement incompatibility (PgBouncer transaction mode):** Mitigate with configurable `db_pooler_mode` (`direct`, `session`, `transaction`) disabling psycopg prepared statements (`prepare_threshold=None`) in transaction mode.
4. **JWT claim tampering / HMAC confusion:** Mitigate with Supabase asymmetric signing keys + `profiles` table + `custom_access_token_hook` (never trusting user-editable `user_metadata`), while `OidcAuthenticator` enforces asymmetric-only algorithms.
5. **Metrics leakage or overload:** Mitigate with a bounded async `request_metrics` queue that drops under overload (counting drops), strict aggregate-only `/v1/public/stats` (no PII/content/IDs), and traffic-source derived from authenticated persona (`probe` vs `visitor`).

### Milestones (M0–M8)
- **M0:** Baseline and hygiene (`pre-live-deploy` tag, `live-deploy` branch, baseline checks, `SECURITY.md`, repo hygiene).
- **M1:** Backend hardening (CORS, proxy/security headers, body limit, DB engine options, `init-db` + `0001_init.sql`, Data API lockdown, persistent SQL quota & usage stores, demo safety & public config).
- **M2:** Identity and demo data (`0002_auth_hook.sql`, Supabase OIDC tests, `scripts/seed_supabase_demo.py`, idempotent `cli seed-demo`, `POST /v1/admin/demo/reset`).
- **M3:** Real model path and measured metrics (LiteLLM tier/fallback/embedding wiring, price template, `make eval-live`, `request_metrics` async writer, `/v1/public/stats`, `/v1/public/evals`).
- **M4:** Frontend (`web/` React/TS/Vite app, `docs/DESIGN.md`, 5 screens, required states, a11y + contrast check, Vitest, build, browser screenshots).
- **M5:** Deployment config and CI/CD (`render.yaml`, `web/vercel.json`, GitHub Actions workflows, `docs/DEPLOY.md`).
- **M6:** Live verification kit (`scripts/smoke_live.py`, `scripts/loadtest_live.py`, `scripts/render_readme_metrics.py`, `docs/LIVE_VERIFICATION.md`).
- **M7:** Documentation for recruiters (`README.md`, `docs/CASE_STUDY.md`, `docs/LESSONS.md`, `docs/THREAT_MODEL.md` updates, repo polish checklist).
- **M8:** Final checks (full check suite, offline eval gate, web checks, secret scan, clean git status, final report).

