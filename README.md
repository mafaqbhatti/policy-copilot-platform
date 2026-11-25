<div align="center">

# Policy Copilot Platform

**A production-oriented multi-tenant LLM platform with RBAC-aware RAG, human approvals, guardrails, live telemetry, and regression eval gates.**

![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![React + TypeScript](https://img.shields.io/badge/frontend-React%2019%20%2B%20TS%20strict-1D4ED8)
![FastAPI](https://img.shields.io/badge/FastAPI-Pydantic%20v2-009688)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-green)

**Live Demo (deploy via `docs/DEPLOY.md`):** `https://<your-app>.vercel.app` · **API Docs:** `https://<your-api>.onrender.com/docs`

</div>

---

Policy Copilot Platform is a reference production AI system built around an internal HR/IT policy assistant that proves **controls**, not just chat. Access control runs inside the PostgreSQL retrieval query with Row-Level Security, destructive tool actions pause for SHA-256 hash-bound human approval with separation of duties, and every claim is backed by automated tests and an evaluation gate that fails on regressions. The live architecture pairs a React/TypeScript frontend on Vercel, a hardened FastAPI backend on Render, Supabase PostgreSQL (`pgvector` + RLS) and Auth (asymmetric OIDC + custom access-token hook), and real models via LiteLLM.

## 60-Second Tour (3 Scenarios to Verify)

Open the live URL (or run locally with `make run`), click a demo persona, and verify these three controls yourself:

1. **Role-based document hiding (SQL ACL + Redaction Bar):** Sign in as **Alice Chen (Employee)** and ask *"What is the Project Lighthouse reorganization plan?"* — the executive-only document is withheld inside SQL retrieval and the UI renders a **Redaction Bar** (`requires the exec role`). Open **Trust Console -> Role-diff** to run the exact same question side by side as Employee, IT Agent, and Executive (`Erin Sato` retrieves the cited document).
2. **Prompt-injection blocking + audit trail:** In **Trust Console**, click **Run test** on *Prompt injection attack* — the input guardrail stops instruction override before any document lookup or model spend and writes an audit entry with only the rule ID (never raw sensitive text).
3. **Human approval & refused self-approval:** In **Approvals & runs**, trigger *"Close ticket T-3"* as Alice — execution pauses at `awaiting_approval` bound to the SHA-256 `args_hash` of the exact tool arguments. Clicking *Attempt self-approval* is refused by separation of duties; switch to **Ivy Patel (IT Agent)** to approve and resume the run cleanly.

*(Visual screenshots will be added under `docs/screenshots/` once captured from a live browser render; no placeholder or fabricated screenshots are committed.)*

## Measured Metrics

Every number in the table below is rendered automatically by [`scripts/render_readme_metrics.py`](scripts/render_readme_metrics.py) from committed JSON artifacts only — never hand-typed. Live items read `Not yet measured` until you execute the commands in [`docs/LIVE_VERIFICATION.md`](docs/LIVE_VERIFICATION.md).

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

Full command-by-command evidence and VERIFIED/UNVERIFIED provenance live in [`docs/VERIFICATION.md`](docs/VERIFICATION.md).

## Live Deployment Architecture

```mermaid
flowchart LR
    B[Browser: React + TS on Vercel] -->|Sign in / asymmetric JWT| SA[Supabase Auth<br/>profiles + custom_access_token_hook]
    B -->|HTTPS CORS allow-list<br/>Bearer JWT + direct SSE| API[FastAPI on Render<br/>proxy headers, body limit, demo pause]
    API -->|Supavisor transaction pool<br/>SET LOCAL ROLE + RLS + pgvector| DB[(Supabase PostgreSQL<br/>Data API locked down)]
    API -->|3 tiers + fallbacks + embeddings| LLM[LiteLLM Provider<br/>hard spend cap + SQL quotas]
    API -. bounded async queue .-> RM[(request_metrics)]
    RM --> PUB[GET /v1/public/stats & /evals<br/>visitor vs probe separated]
    GH[GitHub Actions<br/>ci, deploy, keepwarm, probe] --> API
```

### The Twelve Production Layers

| # | Layer | What it enforces | Dev adapter | Production adapter |
|---|---|---|---|---|
| 01 | Model gateway | Typed chat, streaming, embeddings, normalized errors, cost estimates | Fake / demo providers | LiteLLM (3 chat tiers + fallbacks + embeddings) |
| 02 | System prompts | Sandboxed Jinja2 layered prompts with hash and user-text isolation | `prompts/` | `prompts/` |
| 03 | RBAC-aware RAG | Ingestion, poison scan, hybrid RRF with ACL inside SQL, citation validation, I-don't-know gate | SQLite + hash embeddings | Supabase Postgres + pgvector (UNVERIFIED live) |
| 04 | SSE streaming | Typed events, heartbeats, cancellation, retract, direct browser `fetch` reader | FastAPI SSE | Render -> Browser direct SSE |
| 05 | Memory & retention | Token-budgeted history, rolling summaries, scoped facts, user-data erasure, age purge | SQLite | PostgreSQL with FORCE RLS |
| 06 | MCP tools | Platform-owned manifests, strict schemas, timeouts, output caps, untrusted fencing | Local / stdio MCP | Local / stdio MCP |
| 07 | Identity, RBAC & limits | Asymmetric OIDC JWT, deny-by-default policy YAML, rate limits, persistent SQL quotas & usage | Header auth (refused in prod) | Supabase Auth OIDC + `SqlQuotaStore` + `SqlUsageRecorder` |
| 08 | Human approvals | Destructive calls pause bound to SHA-256 `args_hash`, expiry, separation of duties, CAS execution | SQLite | PostgreSQL with RLS |
| 09 | Guardrails | Input, context, output, and tool-argument checks (injection, PII, secrets, URLs, banned topics) | Rules + checksum regex | Same (classifier & Presidio slots reserved) |
| 10 | Cache & router | Tenant/role/prompt/corpus-keyed exact & semantic cache, deterministic tier router | In-memory | Redis + RuleRouter |
| 11 | Resilience & fallbacks | Transient-only retries, per-model circuit breakers, fallback chains, no stream splicing | Fault-injected fake | LiteLLM + `ResilientLLMClient` (UNVERIFIED live) |
| 12 | Observability & evals | Bounded Prometheus metrics, per-layer spans, async `request_metrics`, `/v1/public/stats`, `/v1/public/evals`, 6-suite regression gate | SQLite + in-memory spans | Postgres `request_metrics` + GitHub Actions eval gate |

## Quickstart (Local, No API Key)

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), and Node 20+ (for the React frontend).

```bash
git clone https://github.com/mafaqbhatti/policy-copilot-platform.git
cd policy-copilot-platform
cp .env.example .env
uv sync --frozen
python -m aiplatform.cli seed-demo
AIPLATFORM_CORS_ORIGINS=http://localhost:5173 uvicorn aiplatform.bootstrap:build_app --factory --host 127.0.0.1 --port 8000
```

In a second terminal, start the React frontend:

```bash
cd web
cp .env.example .env.local
npm ci
npm run dev
```

Open `http://localhost:5173`, sign in with one click as any demo persona, or run `python scripts/smoke_live.py --api-url http://127.0.0.1:8000 --vercel-origin http://localhost:5173 --auth-mode dev_header`.

To deploy live on **Supabase + Render + Vercel**, follow [`docs/DEPLOY.md`](docs/DEPLOY.md) step by step.

## Honest Limitations

- **Live cloud & provider paths are UNVERIFIED until you execute [`docs/LIVE_VERIFICATION.md`](docs/LIVE_VERIFICATION.md):** Supabase Auth hook execution, Supavisor transaction pooling (`prepare_threshold=None` + `SET LOCAL ROLE`), `pgvector` HNSW search, live LiteLLM calls (`make eval-live`), Docker builds, and GitHub Actions workflows were written and tested against local fakes/SQLite or syntax-checked only.
- **Local Windows environment blocks native extensions:** On the Windows development host, Windows Application Control blocked loading unsigned native `.pyd`/`.node` extensions (`mypy` mypyc DLL and `@rollup/rollup-win32-x64-msvc.node` for Vitest/Vite), so `mypy`, `vitest run`, `vite build`, and live browser screenshots are marked UNVERIFIED locally and configured to run in GitHub Actions `ubuntu-latest` (`docs/OPEN_QUESTIONS.md` Q-020).
- **Offline eval numbers use stand-ins:** Hash embeddings cause a 30% false-refusal rate on the offline RAG gate, and heuristic guardrails block 64.5% of holdout attacks — guardrails are defense-in-depth, while RBAC, SQL ACLs, and human approvals are the hard security boundary.
- **Free-tier operational trade-offs:** Render free tier spins down after 15 minutes (~60 s cold start handled by the UI's wake progress banner) and Supabase free tier pauses after ~7 days of inactivity; upgrade Render before a recruiter push (`docs/DEPLOY.md` § 10).
- **Rate limiting stays per-process:** Multi-replica deployments need a shared Redis rate limiter behind the existing `RateLimiter` interface (`docs/OPEN_QUESTIONS.md` Q-009).

## What I Would Do Next

1. Replace the per-process token bucket with a Redis Lua sliding-window rate limiter for horizontal scaling across multiple API replicas.
2. Add an asynchronous cross-tenant approval recovery worker running under a dedicated `BYPASSRLS` maintenance role (`docs/OPEN_QUESTIONS.md` Q-008).
3. Calibrate and plug a lightweight hosted injection classifier behind `InjectionClassifier` using a 100+ human-labelled holdout set before gating CI.
4. Wire OpenTelemetry OTLP export to Grafana Tempo / Honeycomb and add a streaming agent loop with mid-run tool-call progress events.

## Documentation

| Document | Purpose |
|---|---|
| [`docs/DEPLOY.md`](docs/DEPLOY.md) | Ordered manual deployment steps (Supabase, Render, Vercel, spend cap, rollback, job-search push) |
| [`docs/LIVE_VERIFICATION.md`](docs/LIVE_VERIFICATION.md) | Every UNVERIFIED item, the command that flips it, and where to record the result |
| [`docs/VERIFICATION.md`](docs/VERIFICATION.md) | Command-by-command verification ledger |
| [`docs/DESIGN.md`](docs/DESIGN.md) | Frontend design system (6 hex tokens, typography, wireframes, anti-tells review) |
| [`docs/CASE_STUDY.md`](docs/CASE_STUDY.md) | Engineering architecture and deployment trade-offs |
| [`docs/LESSONS.md`](docs/LESSONS.md) | Real bugs and constraints encountered during this build |
| [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md) | 29 security threats mapped to automated tests |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | 54+ recorded architecture decisions |
| [`docs/REPO_POLISH.md`](docs/REPO_POLISH.md) | GitHub metadata, topics, pinned repo blurb, and `v1.0.0` release notes |
| [`SECURITY.md`](SECURITY.md) | Security model and vulnerability reporting policy |

## Author & License

Built by **M. Afaq Bhatti** ([GitHub](https://github.com/mafaqbhatti)). Licensed under Apache-2.0 — see [`LICENSE`](LICENSE).
