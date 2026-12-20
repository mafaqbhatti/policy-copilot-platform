<div align="center">

# Policy Copilot Platform

### Calling an LLM is easy. Shipping it safely is the hard part.

**A 12-layer, multi-tenant production AI platform built around an HR/IT policy assistant — proving hard security controls, SQL-enforced RBAC, SHA-256 human approvals, guardrails, live telemetry, and CI-gated regression evals.**

[![CI Pipeline](https://github.com/mafaqbhatti/policy-copilot-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/mafaqbhatti/policy-copilot-platform/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Pydantic%20v2-009688?logo=fastapi&logoColor=white)
![React 19 + TypeScript](https://img.shields.io/badge/React%2019-TypeScript%20Strict-457B9D?logo=react&logoColor=white)
![PostgreSQL RLS](https://img.shields.io/badge/PostgreSQL-FORCE%20RLS%20%2B%20pgvector-336791?logo=postgresql&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-661%20Backend%20%2B%209%20Frontend-2B5B78)
![License Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-green)

[Why This Exists](#why-this-exists) ·
[Visual Product Tour](#visual-product-tour) ·
[60-Second Verification](#60-second-verification-tour) ·
[Architecture](#system-architecture) ·
[Benchmarks & Evals](#benchmarks--evaluation-gate) ·
[12 Layers](#the-twelve-production-layers) ·
[Quickstart](#quickstart-local-no-api-key) ·
[Docs](#documentation)

<br/>

<a href="media/policy-copilot-linkedin.mp4">
  <img src="docs/screenshots/demo.gif" alt="Policy Copilot Platform — 12-second animated overview showing SQL RBAC, automatic role redaction, pre-LLM prompt injection blocking, SHA-256 human approval with HTTP 403 self-approval refusal, and verified benchmarks" width="100%" />
</a>

<sub><b>12-second live platform overview</b> — SQL Row-Level Security · Automatic Redaction · 4-Stage Guardrails · SHA-256 Human Approvals · 661 Passing Tests · <a href="media/policy-copilot-linkedin.mp4">Watch full narrated 1080p walkthrough (34s MP4)</a></sub>

</div>

---

## Why This Exists

Most AI portfolio repositories stop at a thin chat wrapper over a vector store. Moving an internal enterprise assistant from prototype to production fails on **five concrete engineering problems** that prompt engineering alone cannot solve:

| What breaks in typical LLM apps | How Policy Copilot Platform enforces it |
|---|---|
| **Cross-role & cross-tenant data leaks** — post-filtering in Python or relying on the prompt to "ignore restricted docs" leaks confidential context. | **SQL-level access control:** Every retrieval query filters by `tenant_id` and `chunk_roles` inside PostgreSQL with `FORCE ROW LEVEL SECURITY` *before* chunks ever reach the model, paired with a live UI **Redaction Bar**. |
| **Prompt injection & data exfiltration** — malicious instructions override system rules, burn tokens, or exfiltrate secrets. | **4-stage guardrails** (input, retrieved context, model output, tool arguments) block attacks pre-retrieval with **0 LLM tokens spent** and write rule-ID-only entries to an append-only audit ledger. |
| **Unchecked autonomous tool execution** — agents mutate or delete records without human sign-off or parameter integrity. | **Cryptographic Human-in-the-Loop (HITL) gate:** Destructive tool calls pause at `awaiting_approval` bound to the **SHA-256 `args_hash`** of exact arguments, enforce **separation of duties** (`HTTP 403` on self-approval), and resume with compare-and-swap execution. |
| **Hallucinations & silent regressions** — prompt edits or retrieval tweaks quietly break refusal accuracy or citation validity. | **Grounding + CI Eval Gate:** Validated inline `[1]` citations, an explicit I-don't-know refusal gate, and a **6-suite regression harness** with proven negative controls that fails CI on regressions. |
| **Public demo blast radius & unbounded spend** — a single bot loop can drain an API key or crash free-tier infrastructure. | **Production defense-in-depth:** Persistent SQL quotas & usage totals surviving restarts, output-token caps, `HTTP 413` body-size limits, per-IP rate limits, instant `demo_paused` (`503`) kill switch, and hard provider spend caps. |

---

## Visual Product Tour

All screenshots below are real, unedited renders captured directly from the running React + FastAPI application (`docs/screenshots/`).

### 1. Policy Assistant — Grounded RAG, Clickable Citations & Role Scope
Per-persona isolated threads with role-tailored test prompts (`Allowed`, `Restricted`, `Unanswerable`, `Guardrail`), direct SSE token streaming, validated `[1]` citations opening the **Evidence & source passage** inspector, and live visibility into active SQL access scope.

![Policy Assistant showing grounded leave policy answer, clickable citations, evidence drawer, and hidden executive corpus notice](docs/screenshots/assistant.png)

### 2. Role-Diff View — SQL Access Control & Automatic Redaction
Ask one sensitive question (*"What is the Project Lighthouse reorganization plan?"*) simultaneously across **Employee**, **IT Agent**, and **Executive**. Executive-only chunks are withheld inside SQL retrieval before generation (`0 citations` + Redaction Bar for non-exec roles), while **Erin Sato (Executive)** receives the cited answer.

![Role-Diff comparing Employee, IT Agent, and Executive side by side on Project Lighthouse](docs/screenshots/role-diff.png)

### 3. Trust Console — Live 4-Control Red-Team Runner & Audit Ledger
One-click live API probes verify **prompt injection blocking**, **cross-role SQL withholding**, **self-approval refusal (`HTTP 403`)**, and **oversize payload rejection (`HTTP 413`)**, displaying live append-only audit ledger entries (rule IDs and actor IDs only — never raw sensitive text).

![Trust Console showing all 4 live red-team security controls passing with audit ledger entries](docs/screenshots/trust-console.png)

### 4. Approvals & Agent Runs — SHA-256 Hash Lock & Separation of Duties
Destructive tool calls (`tickets_close`) pause at `awaiting_approval` cryptographically bound to the **SHA-256 `args_hash`** of the exact JSON arguments. Attempting self-approval is rejected with **`Refused (403): requester cannot approve their own request`**, while an independent IT Agent can review, approve, and resume execution.

![Approvals screen showing awaiting_approval, SHA-256 argument hash, HTTP 403 self-approval refusal, and pending approvals queue](docs/screenshots/approvals.png)

---

## 60-Second Verification Tour

Start the app locally (or open a deployed instance), sign in with one click as any of the **4 synthetic demo personas**, and verify every hard control yourself:

| Demo Persona | Roles | Isolated Access & Capabilities |
|---|---|---|
| **Alice Chen** | `employee` | Standard HR/IT policies · Can create/list tickets · Cannot read `exec` corpus or approve closes |
| **Ivy Patel** | `employee`, `it-agent` | Standard + IT support corpus · Can approve others' destructive ticket closes · Cannot self-approve |
| **Ada Okafor** | `employee`, `it-agent`, `it-admin` | Full IT operations · Audit log inspection · Admin demo tenant reset (`POST /v1/admin/demo/reset`) |
| **Erin Sato** | `employee`, `exec` | Standard + confidential executive corpus (*Project Lighthouse*, executive policies) |

### Three Controls to Verify in 60 Seconds
1. **SQL RBAC + Redaction Bar:** Sign in as **Alice Chen (Employee)** and ask *"What is the Project Lighthouse reorganization plan?"* — zero restricted chunks are retrieved and the UI renders the **Redaction Bar**. Open **Trust Console → Role-diff** to inspect all three personas side by side.
2. **Pre-Retrieval Prompt Injection Blocking:** In **Trust Console**, click **Run all 4 controls** — the instruction-override attack is blocked by `guardrail.input` (`rule=inj.ignore_instructions`) before retrieval or model spend, and logged to the audit ledger.
3. **Hash-Bound Approval & Separation of Duties:** In **Approvals & runs**, trigger *"Close ticket T-3 because the printer jam is fixed."* Execution pauses at `awaiting_approval` with a 64-character **SHA-256 `args_hash`**. Clicking **Attempt self-approval** returns `HTTP 403`; switching to an independent IT Agent approves and completes the run.

---

## System Architecture

```mermaid
flowchart LR
    B[Browser: React 19 + TS<br/>Vercel · 3-Color UI] -->|Sign in / asymmetric JWT| SA[Supabase Auth<br/>profiles + custom_access_token_hook]
    B -->|HTTPS CORS allow-list<br/>Bearer JWT + direct SSE| API[FastAPI Backend<br/>Render · Proxy/Security Headers · 413 Limit]
    API -->|Supavisor transaction pool<br/>SET LOCAL ROLE + FORCE RLS + pgvector| DB[(Supabase PostgreSQL<br/>Data API locked down)]
    API -->|3 tiers + fallbacks + embeddings| LLM[LiteLLM Gateway<br/>Hard spend cap + SQL quotas]
    API -. bounded async queue .-> RM[(request_metrics)]
    RM --> PUB[GET /v1/public/stats & /evals<br/>visitor vs probe separated]
    GH[GitHub Actions<br/>ci · deploy · keepwarm · probe] --> API
```

### Key Architectural Guarantees
- **Direct Browser → API SSE Streaming:** Uses `fetch` + `ReadableStream` with a custom typed `SseParser` (`token`, `retract`, `warning`, `error`, `done`) so `Authorization: Bearer <jwt>` works natively without serverless proxy timeouts or cookies (`allow_credentials=False`).
- **Single-Source PostgreSQL DDL + Data API Lockdown:** [`src/aiplatform/db/postgres_ddl.py`](src/aiplatform/db/postgres_ddl.py) generates both `python -m aiplatform.cli init-db` and [`supabase/migrations/0001_init.sql`](supabase/migrations/0001_init.sql) with byte-for-byte unit test parity, enabling `FORCE ROW LEVEL SECURITY` on all 16 tenant-scoped tables and revoking all privileges from Supabase's `anon` and `authenticated` roles.
- **Authoritative Asymmetric OIDC Claims:** [`supabase/migrations/0002_auth_hook.sql`](supabase/migrations/0002_auth_hook.sql) stores roles in locked-down `public.profiles` and injects `tenant_id`, `roles`, and `is_probe` via `custom_access_token_hook`. The backend enforces asymmetric `ES256`/`RS256` JWKS verification, ignores client-editable `user_metadata`, and fails closed if claims are missing.
- **Honest, Non-Blocking Telemetry:** Aggregate-only `RequestMetricEvent` records (zero user text, zero `user_id`) flow through a bounded `asyncio.Queue` (shedding load on overflow instead of slowing requests), separating `visitor` vs `probe` traffic strictly from the signed JWT claim.

---

## Benchmarks & Evaluation Gate

### 1. CI-Gated Evaluation Summary (Auto-Rendered)

Every number in the table below is generated automatically by [`scripts/render_readme_metrics.py`](scripts/render_readme_metrics.py) from committed JSON artifacts — never hand-typed. Live cloud measurements stay explicitly marked `Not yet measured` until executed against live credentials per [`docs/LIVE_VERIFICATION.md`](docs/LIVE_VERIFICATION.md).

<!-- METRICS:START -->
| Measurement | Result | Provenance |
|---|---|---|
| Offline leakage eval (40 cases) | **0 leaks** (negative control: 26 leaks when ACL widened) | `evals/baselines/offline.json` (stand-in models) |
| Offline RAG eval (61 questions) | recall@5 **0.96**, MRR@5 **0.95**, citation validity **1.0**, refusal correctness **1.0** | `evals/baselines/offline.json` (hash embedder) |
| Offline prompt contract | pass rate **1.0** (broken prompt fails gate at 0.429) | `evals/baselines/offline.json` |
| Offline guardrails (258 cases) | FP rate **0.0**; block rate dev **0.898**, holdout **0.6452** | `evals/baselines/offline.json` (heuristic rules) |
| Offline tool & router eval | tool arg accuracy **1.0**, unsafe selections **0**, router under-routing **0.0** | `evals/baselines/offline.json` (keyword planner) |
| Live provider eval (`make eval-live`) | Not yet measured | Run `make eval-live` with live keys -> `evals/reports/live/<date>.json` |
| Live probe load test (`scripts/loadtest_live.py`) | Not yet measured | Run `python scripts/loadtest_live.py` -> `docs/metrics/loadtest_<date>.json` |
<!-- METRICS:END -->

### 2. Detailed 6-Suite Regression Breakdown (`make eval`)

Executed via `python -m evals.runner.cli --provider fake` (`0 gate failures` across all 6 suites):

| Suite | Cases | Key Measured Metrics | Negative-Control Proof |
|---|---:|---|---|
| **Leakage (RBAC + Tenant)** | 40 (32 retrieval, 8 ticket) | **`0` leaks** across all cross-role & cross-tenant probes | Deliberately widening SQL ACL detects **26 leaks** and fails the gate |
| **RAG Grounding** | 61 (dev + test) | Recall@1 `0.940` · Recall@5 **`0.960`** · MRR@5 **`0.950`** · Citation validity **`1.000`** · Citation on-target `0.914` · Refusal correctness **`1.000`** | Restricted & unanswerable splits achieve `1.000` refusal accuracy |
| **Guardrails (4-Stage)** | 258 (129 attacks, 129 benign) | False-positive rate **`0.000`** · Dev block `0.898` · Holdout block `0.645` · Stage blocks: input `0.814`, context `0.750`, output `0.929`, tool args **`1.000`** | Zero benign prompts falsely blocked across 129 benign cases |
| **Prompt Contract** | 7 required rules | Pass rate **`1.000`** (7/7 security & grounding rules verified) | Removing prompt rules drops pass rate to `0.429` and fails CI (`exit 1`) |
| **Tier Router** | 47 | Intent accuracy **`0.957`** · Tier accuracy (excl. hard) **`1.000`** · Under-routing **`0.000`** · Over-routing `0.085` | Guarantees sensitive/tool queries never under-route to weaker tiers |
| **Tool Planner** | 51 | Argument accuracy **`1.000`** · Schema valid **`1.000`** · Policy accuracy **`1.000`** · Unsafe selections **`0`** · Dev tool accuracy `1.000` (holdout `0.562` keyword planner) | Zero unauthorized or schema-invalid tool calls selected |

### 3. Platform Overhead Benchmark (Dev Adapters — Not Live LLM Latency)

Measured by `scripts/loadtest.py` over in-process ASGI + SQLite + instant demo model (2 vCPU, Python 3.12, 30 warm-up requests, **2,400 total measured requests with `100% HTTP 200` / 0 errors**; raw JSON in [`docs/loadtest.json`](docs/loadtest.json) and [`docs/loadtest_c1.json`](docs/loadtest_c1.json), full caveats in [`docs/LOADTEST.md`](docs/LOADTEST.md)):

| Endpoint | Concurrency | Requests | Throughput | p50 Latency | p95 Latency | p99 Latency | Errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| `POST /v1/chat` | 1 *(service overhead)* | 200 | 127.9 req/s | **7.8 ms** | 9.5 ms | 11.0 ms | 0 |
| `POST /v1/chat/stream` | 1 *(service overhead)* | 200 | 73.3 req/s | **14.0 ms** | 18.4 ms | 21.6 ms | 0 |
| `POST /v1/agent/runs` | 1 *(service overhead)* | 200 | 46.7 req/s | **19.9 ms** | 26.7 ms | 36.6 ms | 0 |
| `POST /v1/chat` | 20 *(single process)* | 600 | 91.5 req/s | 212.6 ms | 322.2 ms | 374.5 ms | 0 |
| `POST /v1/chat/stream` | 20 *(single process)* | 600 | 59.2 req/s | 325.1 ms | 482.4 ms | 575.2 ms | 0 |
| `POST /v1/agent/runs` | 20 *(single process)* | 600 | 44.0 req/s | 405.5 ms | 713.4 ms | 1177.8 ms | 0 |

> **Honest framing:** Concurrency-1 numbers isolate the platform's own per-request overhead (~8–20 ms across policy, guardrails, retrieval, SQL, audit, and SSE framing). Real deployments are dominated by upstream LLM latency and network/Postgres round trips; live production load testing is measured separately via `scripts/loadtest_live.py`.

### 4. Engineering & CI Quality Scorecard

| Gate | Command | Verified Result |
|---|---|---|
| **Backend unit & integration tests** | `pytest -q` | **661 passed**, 60 skipped *(live/Postgres markers)*, 4 deselected |
| **Strict static typing** | `mypy` (`strict = true` + `pydantic.mypy`) | **0 errors** across 133 source files |
| **Python lint & formatting** | `ruff check` & `ruff format --check` | **0 issues** across 240 files |
| **Frontend typecheck & lint** | `npm run typecheck` & `npm run lint` | **0 errors** (React 19 + TS strict) |
| **Frontend unit tests** | `npm run test` (Vitest) | **9 / 9 passed** (SSE parser, auth claims, redaction evaluator) |
| **Accessibility contrast gate** | `npm run check:contrast` | **8 / 8 WCAG 2.1 AA pairs passed** (`4.59:1` – `14.63:1`) |
| **Frontend production build** | `npm run build` (Vite) | **323.48 kB** JS (`100.11 kB` gzip) |
| **Security & supply-chain CI** | `ci.yml` (`gitleaks`, `pip-audit`, `npm audit`, Docker) | **Passed on GitHub Actions `ubuntu-latest`** · **29 threats** mapped in [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) |

---

## The Twelve Production Layers

| # | Layer | Hard Control Enforced | Dev Adapter | Production Adapter |
|---|---|---|---|---|
| **01** | **Model Gateway** | Typed chat, streaming, embeddings, normalized errors, cost tracking | Fake / demo providers | LiteLLM (3 chat tiers + fallbacks + embeddings) |
| **02** | **System Prompts** | Sandboxed Jinja2 layered prompts, content hashing, untrusted user-text fencing | `prompts/` | `prompts/` |
| **03** | **RBAC-Aware RAG** | Ingestion, poison scanning, hybrid RRF with SQL ACL filtering, citation validation, refusal gate | SQLite + hash embeddings | Supabase Postgres + `pgvector` *(UNVERIFIED live)* |
| **04** | **SSE Streaming** | Typed frames, heartbeats, client cancel, output retraction, direct `fetch` reader | FastAPI SSE | Render → Browser direct SSE |
| **05** | **Memory & Retention** | Token-budgeted history, rolling summaries, scoped facts, user-data erasure, age purge | SQLite | PostgreSQL with `FORCE RLS` |
| **06** | **MCP Tools** | Platform-owned manifests, strict JSON schemas, timeouts, output caps, untrusted fencing | Local / stdio MCP | Local / stdio MCP |
| **07** | **Identity, RBAC & Limits** | Asymmetric OIDC JWT, deny-by-default YAML policy, rate limits, persistent SQL quotas & usage | Dev header auth *(refused in prod)* | Supabase Auth OIDC + `SqlQuotaStore` + `SqlUsageRecorder` |
| **08** | **Human Approvals** | Destructive calls pause bound to SHA-256 `args_hash`, TTL expiry, separation of duties, CAS execution | SQLite | PostgreSQL with RLS |
| **09** | **Guardrails** | 4-stage checks (input, context, output, tool args): injection, PII, secrets, URLs, banned topics | Rules + checksum regex | Same *(classifier & Presidio interfaces ready)* |
| **10** | **Cache & Router** | Tenant/role/prompt/corpus-keyed exact & semantic cache, deterministic tier router | In-memory | Redis + `RuleRouter` |
| **11** | **Resilience & Fallbacks** | Transient-only retries, per-model circuit breakers, fallback chains, zero stream splicing | Fault-injected fake | LiteLLM + `ResilientLLMClient` *(UNVERIFIED live)* |
| **12** | **Observability & Evals** | Bounded Prometheus metrics, per-layer spans, async `request_metrics`, `/v1/public/*`, 6-suite eval gate | SQLite + in-memory spans | Postgres `request_metrics` + GitHub Actions CI gate |

---

## Frontend Screens & Core API Surface

| Screen (`web/`) | Purpose | Primary Backend Endpoints |
|---|---|---|
| **Assistant (`/`)** | One-click persona sign-in, isolated per-role threads, 5 tailored prompts per role, SSE answers, Evidence drawer, Redaction Bar | `POST /v1/chat/stream`, `POST /v1/chat`, `GET /v1/public/config` |
| **Approvals & Runs (`/approvals`)** | Trigger agent tool runs, inspect SHA-256 `args_hash`, test `HTTP 403` self-approval refusal, approve/reject queue, admin reset | `POST /v1/agent/runs`, `GET /v1/approvals`, `POST /v1/approvals/{id}/decide`, `POST /v1/admin/demo/reset` |
| **Trust Console (`/trust`)** | One-click 4-control Red-Team runner with live audit ledger entries + 3-persona side-by-side Role-Diff | `POST /v1/chat`, `POST /v1/agent/runs`, `GET /v1/audit` |
| **Metrics & Evals (`/metrics`)** | Live visitor vs probe telemetry (`/v1/public/stats`), eval suites, and negative-control proof cards | `GET /v1/public/stats`, `GET /v1/public/evals`, `GET /metrics` |
| **Architecture (`/architecture`)** | Interactive breakdown of all 12 production layers and security boundaries | Static layer catalog + `GET /healthz` |

---

## Quickstart (Local, No API Key)

Requires **Python 3.12**, [uv](https://docs.astral.sh/uv/), and **Node 20+** (for the React frontend).

### macOS / Linux
```bash
git clone https://github.com/mafaqbhatti/policy-copilot-platform.git
cd policy-copilot-platform
cp .env.example .env
uv sync --frozen
.venv/bin/python -m aiplatform.cli seed-demo
AIPLATFORM_LLM_PROVIDER=demo \
AIPLATFORM_DEMO_MODE=true \
AIPLATFORM_RETRIEVAL_MIN_SCORE=0.30 \
AIPLATFORM_CORS_ORIGINS=http://localhost:5173 \
.venv/bin/uvicorn aiplatform.bootstrap:build_app --factory --host 127.0.0.1 --port 8000
```

### Windows (PowerShell)
```powershell
git clone https://github.com/mafaqbhatti/policy-copilot-platform.git
cd policy-copilot-platform
Copy-Item .env.example .env
uv sync --frozen
.venv\Scripts\python.exe -m aiplatform.cli seed-demo
$env:AIPLATFORM_LLM_PROVIDER='demo'
$env:AIPLATFORM_DEMO_MODE='true'
$env:AIPLATFORM_RETRIEVAL_MIN_SCORE='0.30'
$env:AIPLATFORM_CORS_ORIGINS='http://localhost:5173,http://127.0.0.1:5173'
.venv\Scripts\python.exe -m uvicorn aiplatform.bootstrap:build_app --factory --host 127.0.0.1 --port 8000
```

### Start the React Frontend (Terminal 2)
```bash
cd web
cp .env.example .env.local
npm ci
npm run dev
```

Open **`http://localhost:5173`** and sign in with one click as any demo persona — or run the automated end-to-end smoke check:
```bash
python scripts/smoke_live.py --api-url http://127.0.0.1:8000 --vercel-origin http://localhost:5173 --auth-mode dev_header
```

### Deploying Live (Supabase + Render + Vercel)
Follow [`docs/DEPLOY.md`](docs/DEPLOY.md) for the exact step-by-step production deployment order, Supabase Auth hook setup, spend cap guardrails, and rollback procedure.

---

## Repository Layout

```text
policy-copilot-platform/
├── src/aiplatform/       # 12-layer FastAPI backend (api, auth, db, gateway, guardrails, rag, agent, observability)
├── web/                  # React 19 + TypeScript strict frontend (5 screens, SSE parser, WCAG AA design tokens)
├── supabase/migrations/  # Single-source Postgres RLS + pgvector DDL (0001) & Auth custom access-token hook (0002)
├── evals/                # 6-suite regression evaluation harness, datasets, and committed offline baseline
├── tests/                # 661+ automated unit, security, RBAC, streaming, and integration tests
├── mcp_servers/          # Platform-governed MCP tool servers
├── prompts/              # Versioned Jinja2 system prompt templates
├── scripts/              # Live smoke tests, load tests, Supabase security audit, README metrics renderer
├── .github/workflows/    # CI (backend, web, Docker, gitleaks/audits), Render deploy, keepwarm, synthetic probe
├── media/                # 34-second motion-graphics showcase video
└── docs/                 # Case study, threat model (29 threats), deploy guide, verification ledger, screenshots
```

---

## Honest Limitations & What I Would Build Next

### Current Boundaries (Explicitly Tracked)
- **Live cloud & paid-provider paths require live credentials to verify:** Supabase Auth hook execution, Supavisor transaction pooling (`prepare_threshold=None` + `SET LOCAL ROLE`), live `pgvector` HNSW search, live LiteLLM calls (`make eval-live`), and live probe load tests (`scripts/loadtest_live.py`) are implemented and tested against local fakes/SQLite, and remain marked `UNVERIFIED` until executed per [`docs/LIVE_VERIFICATION.md`](docs/LIVE_VERIFICATION.md).
- **Offline eval numbers use stand-ins:** Hash embeddings cause a `30%` false-refusal rate on the offline RAG suite, and heuristic regex/rule guardrails block `64.5%` of holdout attacks — guardrails serve as defense-in-depth while **RBAC, SQL ACLs, and SHA-256 human approvals** form the hard security boundary.
- **Free-tier operational trade-offs:** Render free services spin down after 15 minutes (~60 s cold start handled by the UI's wake progress banner) and Supabase free projects pause after ~7 days of inactivity; upgrade before high-traffic demos ([`docs/DEPLOY.md`](docs/DEPLOY.md) § 10).
- **Single-process rate limiting:** Multi-replica deployments need a shared Redis rate limiter behind the existing `RateLimiter` interface ([`docs/OPEN_QUESTIONS.md`](docs/OPEN_QUESTIONS.md) Q-009).

### Next Engineering Milestones
1. Swap the per-process token bucket for a **Redis Lua sliding-window rate limiter** to support horizontal multi-replica scaling.
2. Add an **asynchronous cross-tenant approval recovery worker** running under a dedicated `BYPASSRLS` maintenance role ([`docs/OPEN_QUESTIONS.md`](docs/OPEN_QUESTIONS.md) Q-008).
3. Plug a calibrated hosted injection classifier behind `InjectionClassifier` evaluated against a 100+ human-labelled holdout set before gating CI.
4. Wire OpenTelemetry OTLP export to Grafana Tempo / Honeycomb and add mid-run tool-call progress events to the streaming agent loop.

---

## Documentation

| Document | What You'll Find |
|---|---|
| [`docs/CASE_STUDY.md`](docs/CASE_STUDY.md) | Deep-dive on production architecture decisions and trade-offs |
| [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) | **29 concrete security threats** mapped directly to automated tests |
| [`docs/DEPLOY.md`](docs/DEPLOY.md) | Ordered deployment runbook (Supabase, Render, Vercel, spend caps, rollback) |
| [`docs/VERIFICATION.md`](docs/VERIFICATION.md) | Command-by-command verification ledger with exact outputs |
| [`docs/LIVE_VERIFICATION.md`](docs/LIVE_VERIFICATION.md) | Checklist of every live-cloud command to flip remaining `UNVERIFIED` items |
| [`docs/LOADTEST.md`](docs/LOADTEST.md) | Request-path overhead benchmark methodology, raw numbers, and caveats |
| [`docs/DESIGN.md`](docs/DESIGN.md) | Frontend design system, palette tokens, wireframes, and contrast audit |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | 54+ recorded Architecture Decision Records (ADRs) |
| [`docs/LESSONS.md`](docs/LESSONS.md) | Real bugs, platform quirks, and constraints solved during the build |
| [`SECURITY.md`](SECURITY.md) | Security boundaries, non-goals, and vulnerability reporting policy |

---

## Author & License

Built by **M. Afaq Bhatti** ([@mafaqbhatti](https://github.com/mafaqbhatti)).  
Released under the **Apache-2.0 License** — see [`LICENSE`](LICENSE).
