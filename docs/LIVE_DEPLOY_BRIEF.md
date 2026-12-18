# Prompt: Take Policy Copilot Platform Live (Vercel + Supabase + Render)

*How to use: open the repository in Antigravity. Save this whole prompt as docs/LIVE_DEPLOY_BRIEF.md and commit it. Start a conversation in Planning mode and send: Read docs/LIVE_DEPLOY_BRIEF.md in full and execute it. The agent works through all milestones, committing as it goes, and stops only at the end. If your usage limit stops it, wait for the reset and write: Continue. If the conversation gets long or confused, start a new one with the same sentence; the brief and docs/STATUS.md carry the state.*

---

## 1. Role and goal

You are a senior production AI engineer. The repository open in this workspace is a finished reference platform: 12 layers, FastAPI backend, 39 commits, a strong test suite and honest docs. Your job is to turn it into a live, recruiter-ready portfolio system: a React frontend on Vercel, the FastAPI backend on Render, Postgres and Auth on Supabase, and a real LLM through the existing LiteLLM adapter.

Success means a recruiter opens one URL, signs in with one click as a demo persona, and within five minutes can verify for themselves: cited answers, role-based document hiding, prompt-injection blocking, a human approval flow, and live metrics. Every number shown anywhere (UI, README, docs) must come from a measured run, never typed by hand.

Do not rebuild what exists. Extend it. All existing tests must keep passing.

## 2. Audit facts (re-verify each before relying on it)

Already checked by the auditor on the supplied zip: `uv sync --frozen` works, pytest gives 606 passed and 60 skipped, ruff is clean, mypy strict is clean on 129 files. The Python package is `aiplatform` and stays that way (decision D-054). `.env` is untracked and identical to `.env.example`.

Gaps to fix:

1. No CORS middleware, so a Vercel frontend cannot call the API.
2. Rate limits, quota and the usage recorder default to in-memory (`limits/factory.py`, `api/app.py`). Budget caps reset on every restart or spin-down. `SqlQuotaStore` exists but is not wired in.
3. No migrations. The Postgres schema comes only from `db/postgres_ddl.create_postgres_schema`, called from the repository. Alembic is a dependency but unused. Tables would land in `public`, which Supabase exposes through its Data API unless locked down.
4. `make_engine` calls plain `create_engine(url)`: no pool sizing, SSL option or prepared-statement setting for a pooled Supabase connection. RLS uses `SET LOCAL ROLE aiplatform_app` and `set_config('app.tenant_id', ..., true)`, which is transaction-safe, but `SET LOCAL ROLE` needs the login role to be allowed to SET that role.
5. The pgvector path (VERIFY markers in `postgres_ddl.py` and `postgres_repo.py`) was never run. `embedding_dim` defaults to 64 for the hash embedder.
6. OIDC accepts only asymmetric algorithms, and `_dig` supports dotted claim paths, so Supabase Auth can be the identity provider. Nothing is configured for it yet.
7. Metrics are in-process Prometheus counters: they reset on restart and cannot feed a public page.
8. Dockerfile, compose, Keycloak realm, Grafana JSON and the GitHub Actions workflow are UNVERIFIED.
9. The UI is one unstyled static page that sends dev identity headers, which env=prod refuses.
10. Hygiene: a stray PDF named for someone called Kai in the repo root, an uncommitted README change, and a `.env` in the project folder (untracked; keep it that way).
11. Offline eval numbers use stand-ins (hash embedder, keyword planner). Live numbers do not exist yet.

Hosting facts (checked on the providers’ own pages): Render free web services spin down after 15 minutes without traffic and take about a minute to start; a free workspace gets 750 instance hours per month; free Render Postgres expires, which is why Supabase is the database; local disk is ephemeral. Supabase free projects pause after about a week of low activity and have a 500 MB database. Design for all of this.

## 3. Operating rules (follow strictly)

1. Never invent an API, flag or config key. Before using a library, install it and read its real typings or source (supabase-js, vite, react, playwright and so on). Mark anything unverifiable `# VERIFY:` and list it in docs/OPEN_QUESTIONS.md.
2. Never claim something works unless you ran it. docs/VERIFICATION.md records each claim as VERIFIED (command and real result) or UNVERIFIED.
3. You run on my machine with network access. Build, test, run local services (use Docker for a local Postgres with pgvector if Docker is available) and check the UI in the built-in browser. Do not log in to, create, deploy or change anything on Vercel, Render, Supabase, GitHub or the LLM provider, and do not run provider CLIs that act on those accounts. Anything that needs them is written, tested against fakes or local services, and marked UNVERIFIED until I run the live kit (milestone M6). Never fabricate a live result. Never hand-type a metric.
4. Secrets never appear in the repo, logs, chat or the frontend bundle, and you never ask me to paste a secret into chat. Local secrets live in gitignored env files. The Supabase service-role key is used only by local scripts that read it from my shell, and is never given to Render or Vercel. The frontend gets only the Supabase URL and anon key.
5. Git: before anything else confirm the working tree is clean, tag the current commit `pre-live-deploy` and create the branch `live-deploy`. Commit automatically after every finished task with a conventional message and a small, focused diff. Never push, never force, never rewrite history, never commit secrets, `.env` files or build output.
6. Terminal: run only project commands (git, uv, pytest, ruff, mypy, npm, and docker build or run for this project). Ask me before sudo, global installs, deleting anything outside build or cache folders, or any command that touches files outside this workspace.
7. `make check` and the offline eval gate stay green after every milestone. If Docker is available, also run the Postgres-marked tests against a local Postgres with pgvector and build the Dockerfile; otherwise mark those UNVERIFIED.
8. If a requirement is ambiguous, pick the safest reading, record it in docs/OPEN_QUESTIONS.md and continue.
9. My usage limit can stop you at any moment. After every finished task, in the same step, tick it in docs/STATUS.md (add a section called Live deployment with the full checklist of M0 to M8) and commit. Never leave a file half written. Write one short progress line in chat per milestone. Do not create a zip or any delivery file. When I write continue, or start a fresh conversation, follow the resume protocol in section 9.
10. Work in Planning mode: write a short implementation plan artifact for each milestone, then execute it. If the conversation grows long, finish the current task, commit, update docs/STATUS.md and tell me to start a fresh conversation.

## 4. Target architecture

```
Browser (Vercel, React)
  -> Supabase Auth: sign-in; JWT carries tenant_id and roles via an access-token hook
  -> Render FastAPI: CORS allow-list, Bearer JWT, SSE directly from the browser (never proxied through Vercel)
       -> Supabase Postgres: pooled connection, RLS, pgvector, app tables
       -> LLM provider via LiteLLM: chat tiers and embeddings, budget-capped
GitHub Actions: checks, eval gate, docker build, secret scan, dependency audit, deploy, keep-warm
```

Environment contract (use the existing AIPLATFORM_ prefix; names below are intent, follow the existing style): env=prod, db url and pooler mode, pool size, CORS origins, OIDC issuer, audience, JWKS url and claim paths, provider keys and model ids for three tiers plus embeddings and fallbacks, embedding dimension, price table path, metrics token, demo-paused switch, demo quotas. Frontend: VITE_API_URL, VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY.

## 5. Milestones (run straight through, no stopping for approval)

**M0, Baseline and hygiene.** Confirm a clean working tree, tag `pre-live-deploy` and create the branch `live-deploy`. Run `make check` and `make eval` and record the baseline in VERIFICATION. Remove the stray PDF named for Kai with `git rm`, inspect the pending README change and commit it if it is intended, keep `.env` untracked, and add `SECURITY.md`. Exit: baseline numbers match the audit (606 passed, 60 skipped, ruff and mypy clean) and the repo is clean.

**M1, Backend hardening.**

- CORS from an explicit origin list, validated at startup, no wildcard when env=prod, no cookies. Tests for allowed origin, denied origin and preflight.
- Proxy-aware serving (forwarded headers from the trusted proxy only), security headers, request-size limit. `/docs` stays readable; `/metrics` stays token-protected.
- Engine options from settings: pool size, overflow, recycle, connect timeout, SSL required, and prepared statements disabled when the pooler is in transaction mode. Document session, transaction and direct modes and which Render should use (check the installed psycopg and SQLAlchemy docs; mark the Supabase side UNVERIFIED).
- `python -m aiplatform.cli init-db` (idempotent) plus a generated `supabase/migrations/0001_init.sql` from the same DDL, with a test that they match. pgvector dimension comes from settings, and startup fails loudly if the embedding model’s dimension differs from the column. Include the explicit grant that lets the login role SET the app role.
- Lock down the Data API: revoke `anon` and `authenticated` on every app table, and write `scripts/check_supabase_security.py` that proves, using the anon key, that nothing is readable or writable.
- Wire `SqlQuotaStore` and add a SQL usage recorder, so budget caps survive restarts. Keep in-memory versions for dev.
- Demo safety: a demo-paused switch that returns a clean maintenance response, low per-user and tenant token quotas, a cap on output tokens, short conversation retention, and a public config endpoint that tells the UI the data is synthetic. Exit: all tests green, new tests for each item.

**M2, Identity and demo data.**

- Supabase Auth as the identity provider. `supabase/migrations/0002_auth_hook.sql` creates a profiles table (user id, tenant id, roles) and a custom access-token hook that adds `tenant_id` and `roles` to the JWT. Configure the OIDC settings for issuer, audience and JWKS URL. Document that the project must use asymmetric signing keys (the platform rejects HMAC by design) and where to enable the hook.
- Tests use locally generated keys and tokens shaped like Supabase’s (issuer format, audience, claim placement). Mark behaviour with real Supabase tokens UNVERIFIED.
- `scripts/seed_supabase_demo.py` (local, reads the service-role key from my environment, idempotent) creates four personas: employee, IT agent, IT admin and executive, plus one dedicated probe user. Public sign-up stays off.
- Seeding: an idempotent `cli seed-demo` for Postgres with real embeddings, and an admin-only `POST /v1/admin/demo/reset` limited to the demo tenant, so tickets return to a known state. Exit: auth, policy and seed tests green.

**M3, Real model path and measured metrics.**

- LiteLLM wiring for three chat tiers, fallbacks and embeddings from env. No model id or price from memory: ship a price-table template with placeholders and say where to fill it. Cost is always labelled an estimate.
- `make eval-live` runs the existing suites with `--provider litellm`, including the retrieval sweep for the real embedder, and writes `evals/reports/live/<date>.json` with model ids, date and config. You never run evals that call a live model or use my provider keys; I run them.
- A `request_metrics` table written by a bounded async writer that drops under overload and counts the drops. Fields: time, route, status, latency, time to first token, tokens in and out, estimated cost, cache hit, model, fallback used, guardrail action, refusal, tool call, approval wait. Traffic source (visitor or probe) comes from the authenticated persona, never from a client header.
- `GET /v1/public/stats` (no auth, rate limited, cached about 60 seconds): windows of 24 hours and 7 days, with request count, error rate, p50, p95 and p99 latency, p50 and p95 time to first token, estimated cost per request, cache hit rate, fallback rate, guardrail actions by type, approvals and median wait, and the rate of I-don’t-know answers. Every figure carries its sample size and window. With no data it returns n=0 and nulls. It exposes no content and no user identifiers.
- `GET /v1/public/evals` serves the committed live eval reports, including the negative-control results (the deliberately broken ACL that produces leaks). Exit: tests green; stats and evals endpoints tested for shape, empty state and absence of personal data.

**M4, Frontend (directory `web/`).**

Stack: Vite, React, TypeScript strict, React Router, supabase-js. Own CSS with design tokens; no UI kit or template that dictates the look. Stream with `fetch` and a stream reader, because EventSource cannot send an Authorization header.

Design process (mandatory): if a frontend or design skill is available in your environment (for example one named frontend-design), read its SKILL.md first and follow it. I do not know of a skill named hallmark, so do not pretend to use one: state in docs/DESIGN.md which skills you actually used. Then write docs/DESIGN.md before any code: 4 to 6 named hex colours, type roles, a layout concept with ASCII wireframes, and principles. Review the plan against this list of tells that make a page look generated, revise whatever matches, and say what you changed:

- cream background with a high-contrast serif and a terracotta accent
- near-black background with one acid-green or vermilion accent
- a broadsheet look of hairline rules and zero radius
- identical rounded cards with the same soft shadow and gradient washes
- an all-caps eyebrow label above every heading, middle-dot meta strings, arrows appended to links, a monospace face for every small label
- a centred hero with a big number and a gradient, emoji used as icons, fade-and-slide on every section, one word of a headline accented

Subject vocabulary to design from: policies, access decisions, audit trails. One memorable element, kept quiet everywhere else: when a document is hidden by role, show a redaction bar with the reason (restricted, requires the exec role) instead of an empty state. Write real copy; no lorem ipsum.

Screens, with the working assistant first and no marketing hero:

1. Assistant: persona switcher, streamed answer, numbered citations that open the source passage, stop button, and handling of retract, degraded retrieval, I-don’t-know and stream errors.
2. Approvals and runs: agent run timeline, the tool call with its argument hash, pending approvals for approver personas, and the refused self-approval.
3. Trust console: a one-click red-team runner (prompt injection, cross-role document request, self-approval, over-quota) that calls the live API as the right persona and shows the platform’s decision with its audit entry; and a role-diff view that asks one question as three personas side by side.
4. Live metrics and evals: from the two public endpoints, showing sample size, window and traffic source, plus the negative control. Show an explicit empty state when n=0; never placeholder numbers.
5. Architecture: the 12 layers from one data file, each linking to code, tests and its VERIFICATION row.

Required states: waking the server (cold start up to about a minute, with honest progress and automatic retry), demo paused, quota reached, signed out. Quality floor: visible keyboard focus, contrast of at least AA checked by a script, reduced motion respected, usable at 360 px width.

Verification: `npm ci`, `tsc --noEmit`, eslint, Vitest (SSE parser, event reducer, redaction logic, persona switching) and `vite build`, with the bundle size recorded. Check the UI in the built-in browser (or Playwright) at desktop and 360 px widths, keep screenshots in docs/screenshots/, and fix what you see; if no browser is available, mark the visual result UNVERIFIED. Exit: all frontend checks green.

**M5, Deployment config and CI/CD.**

- `render.yaml` using the native Python runtime with a pinned Python version, a frozen `uv` install, uvicorn on `$PORT` with proxy headers, health check on `/healthz`, and deploys driven by CI through a deploy hook. Keep the Dockerfile. Build it locally if Docker is available, and in CI; record the result.
- `web/vercel.json` with the SPA rewrite and a strict Content-Security-Policy that allows only the API and Supabase origins.
- GitHub Actions: `ci.yml` (ruff, mypy, pytest, offline eval gate, web checks, docker build, secret scan, dependency audit); `deploy.yml` (after green on main); `keepwarm.yml` (pings `/healthz` and one cheap read through the app on a schedule, with a note that GitHub can pause scheduled workflows in quiet repos); `probe.yml` (a nightly low-volume probe as the probe persona). All UNVERIFIED until they run on GitHub.
- `docs/DEPLOY.md`: my exact ordered steps with no gaps: creating the three accounts and projects, enabling pgvector, running the migrations, enabling asymmetric keys and the auth hook, running the seed script, creating the Render service from the blueprint, the environment variable table for every service, setting a hard spend limit in the LLM provider’s dashboard, creating the Vercel project with root `web/`, setting the CORS origin, and the first smoke test. Include rollback, and a checklist for before a job-search push (a paid Render instance so nothing spins down, confirm Supabase is not paused). Exit: configs lint, YAML validates, CI steps run locally where possible.

**M6, Live verification kit (scripts I run).**

- `scripts/smoke_live.py`: health, auth, a cited answer, the exec document hidden from the employee, an injection blocked, an approval that pauses, self-approval refused, approval by the agent, public stats shape, a CORS preflight from the Vercel origin, and the anon-key check.
- `scripts/loadtest_live.py`: a modest ramp as the probe persona that respects quotas, reports p50, p95 and p99, error count and the cold-start time separately, and writes `docs/metrics/loadtest_<date>.json`.
- `scripts/render_readme_metrics.py`: fills the block between metric markers in README from JSON files only. If a file is missing it writes Not yet measured.
- `docs/LIVE_VERIFICATION.md`: every UNVERIFIED item, the command that flips it, and where to record the result. Exit: scripts tested against the fake and the local app.

**M7, Documentation for recruiters.**

- README restructure: live-URL placeholders, a three-sentence pitch, a 60-second tour with three scenarios, the generated metrics block, architecture, updated honest limitations, and what I would do next. Screenshots only from real renders.
- `docs/CASE_STUDY.md` and `docs/LESSONS.md`, containing only decisions and problems actually met in this work.
- New THREAT_MODEL rows (CORS, public stats leakage, demo abuse and spend, hook claim tampering, service-key exposure), each mapped to a test. The existing doc-consistency test must still pass.
- A repo polish checklist for me: description, topics, pinned repo, release v1.0.0 notes.

**M8, Final checks.** Run `make check`, the offline eval gate, all web checks and a local secret scan (install gitleaks or detect-secrets if needed). Confirm `git status` is clean and the log shows one commit per task. Do not build a zip and do not push. Then write the final report.

## 6. What must be true for this to stand out

- The live site proves controls, not chat: the red-team runner, role diff, approval flow and audit ledger.
- Metrics carry provenance: sample size, window, traffic source (visitor or probe) and the model ids used. Probe traffic is never presented as user traffic.
- The negative controls are visible: the broken ACL and the broken prompt that the gates catch.
- The write-up tells the truth about trade-offs and what broke.

## 7. Final report (only after M8, 25 lines at most)

1. What was added or changed, by milestone
2. Verification: exact commands and real results
3. Everything UNVERIFIED and the script that verifies it
4. My manual steps in order, pointing to docs/DEPLOY.md
5. Open questions and risks

Then stop.

## 8. Start now

Read this entire prompt and the repository. Write docs/PLAN.md (assumptions, risks, task checklist per milestone), create the Live deployment section in docs/STATUS.md, and start M0 on the live-deploy branch.

## 9. Resume protocol (whenever I write continue)

1. Run `git status` and `git log --oneline -10`, then read docs/STATUS.md, docs/PLAN.md and this brief.
2. If a cut-off task left uncommitted changes, read `git diff`, then finish the task or `git restore` those files.
3. Run `make check` to learn the true state. Fix a failure first.
4. Resume at the first unticked task. Never redo ticked, verified work and do not re-summarize it.
5. Continue through M8, then write the final report.
