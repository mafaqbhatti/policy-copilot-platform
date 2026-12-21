<div align="center">

# Policy Copilot Platform

### Calling an LLM is easy. Shipping it safely is the hard part.

**A production-deployed, multi-tenant HR/IT policy copilot engineered with SQL-enforced RBAC (`FORCE RLS` + `pgvector`), 4-stage prompt-injection guardrails, SHA-256 human approvals, and a CI-gated 6-suite eval harness.**

<br/>

**[🚀 Open Live App](https://policy-copilot-web.vercel.app)** &nbsp;·&nbsp;
**[⚡ Live API Health](https://policy-copilot-api.vercel.app/readyz)** &nbsp;·&nbsp;
**[🎥 34s Walkthrough Video](media/policy-copilot-linkedin.mp4)** &nbsp;·&nbsp;
**[📐 Architecture](#system-architecture)** &nbsp;·&nbsp;
**[📊 Benchmarks](#verified-benchmarks--eval-gate)**

<br/>

[![CI Pipeline](https://github.com/mafaqbhatti/policy-copilot-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/mafaqbhatti/policy-copilot-platform/actions/workflows/ci.yml)
![Live Smoke](https://img.shields.io/badge/Live%20Smoke-11%2F11%20Passed-16a34a)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Vercel%20Fluid%20Compute-009688?logo=fastapi&logoColor=white)
![React 19 + TS](https://img.shields.io/badge/React%2019-TypeScript%20Strict-457B9D?logo=react&logoColor=white)
![Supabase RLS](https://img.shields.io/badge/Supabase-FORCE%20RLS%20%2B%20pgvector-3ECF8E?logo=supabase&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-661%20Backend%20%2B%209%20Frontend-2B5B78)
![License Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-green)

<br/>

<a href="https://policy-copilot-web.vercel.app">
  <img src="docs/screenshots/demo.gif" alt="Policy Copilot Platform live demo — SQL RBAC, automatic role redaction, pre-LLM prompt injection blocking, and SHA-256 human approvals" width="880" />
</a>

<sub><b>Live production stack:</b> React 19 (Vercel) · FastAPI Python 3.12 (Vercel Fluid Compute, <code>fra1</code>) · Supabase PostgreSQL 17 (<code>FORCE RLS</code> + 768-dim <code>pgvector</code> + ES256 Auth Hook) · Google Gemini 2.5 via LiteLLM</sub>

</div>

---

## Why This Project Stands Out

Most AI demos wrap an LLM around a vector store and rely on prompts for safety. Enterprise assistants fail in production on **five hard engineering problems** that prompts alone cannot solve:

| Failure Mode | Enforced Control in Policy Copilot Platform | Verified Proof |
|---|---|---|
| **Cross-role & cross-tenant leaks** | Every retrieval query filters by `tenant_id` and `chunk_roles` inside PostgreSQL under `SET LOCAL ROLE aiplatform_app` + `FORCE ROW LEVEL SECURITY` *before* chunks reach the LLM. | **0 leaks** across 40 eval probes; live `exec` doc withheld from `employee` (`smoke_live.py`). |
| **Prompt injection & secret exfiltration** | **4-stage guardrails** (input, retrieved context, output, tool args) block attacks pre-retrieval with **0 LLM tokens spent** and log rule IDs to an append-only audit ledger. | **0.0% false positives** across 129 benign prompts; live injection blocked pre-LLM. |
| **Unsafe autonomous tool calls** | Destructive tools (`tickets_close`) pause at `awaiting_approval` cryptographically bound to the **SHA-256 `args_hash`** of exact arguments, with strict **separation of duties**. | Self-approval refused (**HTTP 403/404**); independent IT Agent approves & completes run. |
| **Hallucinations & silent regressions** | Validated inline `[1]` citations, explicit refusal gate on unanswerable queries, and a **6-suite CI eval gate** with proven negative controls. | **1.00** citation validity & refusal accuracy; broken prompts fail CI (`exit 1`). |
| **API abuse & runaway spend** | Persistent SQL daily user/tenant token quotas, `HTTP 413` body-size caps, asymmetric `ES256` JWT verification, Data API lockdown, and an instant `demo_paused` (`503`) kill switch. | **17/17** Supabase tables return `401` to `anon` GET/POST; live spend capped. |

---

## Try It Live in 60 Seconds

Open **[policy-copilot-web.vercel.app](https://policy-copilot-web.vercel.app)** and test across **4 isolated RBAC personas**:

| Persona | Roles | What to Try |
|---|---|---|
| **Alice Chen** | `employee` | Ask *"How many days of paid annual leave do employees receive?"* → cited answer. Then ask *"What is the Project Lighthouse reorganization plan?"* → withheld in SQL + Redaction Bar. |
| **Erin Sato** | `employee`, `exec` | Ask the same *Project Lighthouse* question → receives grounded executive policy with citations. |
| **Ivy Patel** | `employee`, `it-agent` | In **Approvals & Runs**, trigger a ticket close → pauses at `awaiting_approval` with SHA-256 `args_hash`; self-approval is refused, while another agent can approve & execute. |
| **Ada Okafor** | `employee`, `it-agent`, `it-admin` | Inspect the append-only **Audit Ledger** in **Trust Console** or run the one-click **4-control Red-Team suite**. |

---

## System Architecture

```mermaid
flowchart LR
    U["Browser: React 19 + TS<br/>Vercel · policy-copilot-web"] -->|ES256 Auth JWT| SA["Supabase Auth<br/>profiles + custom_access_token_hook"]
    U -->|Bearer JWT + direct SSE| API["FastAPI Backend · Python 3.12<br/>Vercel Fluid Compute · fra1"]
    API -->|Supavisor Pooler :6543<br/>SET LOCAL ROLE + FORCE RLS + pgvector| DB[("Supabase PostgreSQL 17<br/>17/17 tables anon-locked")]
    API -->|3 chat tiers + 768-dim embeddings| LLM["Google Gemini 2.5<br/>via LiteLLM + Fallbacks"]
    API -. bounded async queue .-> MET[("request_metrics")]
    MET --> PUB["/v1/public/stats & /evals<br/>visitor vs probe separated"]
```

### Core Engineering Decisions
- **Zero-Trust Auth & Data API Lockdown:** Roles live in a locked-down `public.profiles` table (never client-editable `user_metadata`), injected into `ES256` JWTs via `custom_access_token_hook`. All 17 tables revoke `anon` and `authenticated` privileges.
- **Single-Source DDL + Hybrid Retrieval:** [`postgres_ddl.py`](src/aiplatform/db/postgres_ddl.py) generates [`supabase/migrations/0001_init.sql`](supabase/migrations/0001_init.sql) with byte-for-byte test parity, combining `pgvector` HNSW cosine similarity (768-dim) and PostgreSQL `tsvector` full-text search via RRF inside a single RLS-scoped transaction.
- **Direct SSE Streaming & Non-Blocking Telemetry:** The React UI streams tokens directly from FastAPI via `fetch` + `ReadableStream` (`token`, `retract`, `warning`, `done`), while aggregate metrics drain via a bounded `asyncio.Queue` so telemetry never slows user requests.

<details>
<summary><b>View all 12 production layers</b></summary>

| # | Layer | Production Control |
|---|---|---|
| **01** | **Model Gateway** | LiteLLM adapter across 3 Gemini 2.5 tiers + fallback chains + 768-dim embeddings |
| **02** | **System Prompts** | Sandboxed Jinja2 layered templates, prompt hashing, untrusted user-input fencing |
| **03** | **RBAC-Aware RAG** | Poison scanning, hybrid `pgvector` + `tsvector` RRF, SQL ACL filtering, citation validator |
| **04** | **SSE Streaming** | Typed frames, heartbeats, cancellation, sliding-window output retraction |
| **05** | **Memory & Retention** | Token-budgeted history, rolling summaries, scoped facts, user erasure, age purge |
| **06** | **MCP Tools** | Platform-owned manifests, strict JSON schemas, timeouts, output caps |
| **07** | **Identity, RBAC & Limits** | Asymmetric `ES256`/`RS256` JWKS auth, deny-by-default YAML policy, SQL token quotas |
| **08** | **Human Approvals** | SHA-256 `args_hash` lock, TTL expiry, separation of duties, compare-and-swap execution |
| **09** | **Guardrails** | 4-stage injection, PII, secret, URL, and banned-topic checks |
| **10** | **Cache & Router** | Tenant/role/corpus-keyed cache interface + deterministic tier router |
| **11** | **Resilience & Fallbacks** | Transient-only retries, per-model circuit breakers, fallback chains |
| **12** | **Observability & Evals** | Prometheus `/metrics`, async `request_metrics`, `/v1/public/stats`, 6-suite CI eval gate |

</details>

---

## Verified Benchmarks & Eval Gate

- **Live Production Smoke Suite (`scripts/smoke_live.py`):** **11 / 11 passed** against live Vercel + Supabase + Gemini 2.5 (`health/readyz`, `401` auth gate, 5-citation grounded answer, `exec` doc hidden from `employee`, pre-LLM injection block, `awaiting_approval` pause, self-approval refusal, independent approval completion, `/v1/public/stats`, CORS, and 17/17 Supabase `anon` lockdown).
- **CI Quality Gates:** **661** backend tests · **9** frontend Vitest tests · `mypy --strict` (**0 errors**) · `ruff` (**0 issues**) · **8 / 8** WCAG 2.1 AA contrast checks · Gitleaks + `pip-audit` + `npm audit` + Docker build on GitHub Actions.
- **Platform Overhead (`docs/LOADTEST.md`):** **7.8 ms** p50 (`POST /v1/chat`), **14.0 ms** p50 (`POST /v1/chat/stream`), **19.9 ms** p50 (`POST /v1/agent/runs`) at concurrency 1 with **0 errors across 2,400 requests** (isolates framework/policy/SQL overhead; live latency is dominated by upstream LLM calls).

<!-- METRICS:START -->
| Measurement | Result | Provenance |
|---|---|---|
| Offline leakage eval (40 cases) | **0 leaks** (negative control: 26 leaks when ACL widened) | `evals/baselines/offline.json` (stand-in models) |
| Offline RAG eval (61 questions) | recall@5 **0.96**, MRR@5 **0.95**, citation validity **1.0**, refusal correctness **1.0** | `evals/baselines/offline.json` (hash embedder) |
| Offline prompt contract | pass rate **1.0** (broken prompt fails gate at 0.429) | `evals/baselines/offline.json` |
| Offline guardrails (258 cases) | FP rate **0.0**; block rate dev **0.898**, holdout **0.6452** | `evals/baselines/offline.json` (heuristic rules) |
| Offline tool & router eval | tool arg accuracy **1.0**, unsafe selections **0**, router under-routing **0.0** | `evals/baselines/offline.json` (keyword planner) |
| Live provider eval (2026-12-21) | recall@5 **1.0**, citation validity **1.0**, leaks **0.0** (broken ACL: 26) | `evals/reports/live/2026-12-21.json` (model: `gemini/gemini-2.5-flash`, embed: `gemini/gemini-embedding-001`) |
| Live probe load ramp (2026-12-21) | cold start **20546.54 ms**; steady p50 **3121.42 ms**, p95 **15062.72 ms**, p99 **22730.67 ms**; stream TTFT p50 **4008.78 ms**, p95 **6905.27 ms**, errors **0** (n=12) | `docs/metrics/loadtest_2026-12-21.json` (traffic_source=`probe`) |
<!-- METRICS:END -->

> **Live calibration takeaway:** Migrating from hash embeddings to 768-dim `gemini-embedding-001` shifted baseline cosine similarities upward; running our automated threshold sweep caught the gap and retuned `AIPLATFORM_RETRIEVAL_MIN_SCORE` from `0.30` → `0.60`, lifting restricted & unanswerable refusal from `0%` → `100%` while achieving **`recall@5 = 1.00`**, **`MRR@5 = 0.977`**, and cutting false refusals from `30%` → `2%`.

---

## Quickstart (Local, No API Key Required)

Requires **Python 3.12**, [uv](https://docs.astral.sh/uv/), and **Node 20+**.

```bash
# Terminal 1 — FastAPI backend (SQLite + demo provider, no API key needed)
git clone https://github.com/mafaqbhatti/policy-copilot-platform.git
cd policy-copilot-platform
cp .env.example .env && uv sync --frozen
.venv/bin/python -m aiplatform.cli seed-demo
AIPLATFORM_LLM_PROVIDER=demo AIPLATFORM_DEMO_MODE=true AIPLATFORM_CORS_ORIGINS=http://localhost:5173 \
  .venv/bin/uvicorn aiplatform.bootstrap:build_app --factory --host 127.0.0.1 --port 8000

# Terminal 2 — React 19 frontend
cd web && cp .env.example .env.local && npm ci && npm run dev
```

*(On Windows PowerShell, set env vars with `$env:VAR='value'` and use `.venv\Scripts\python.exe`.)*

---

## Honest Trade-Offs & Deep-Dive Docs

- **Serverless per-instance rate limits:** Vercel Fluid Compute scales statelessly, so in-memory token buckets reset across cold instances (persistent SQL quotas still enforce hard daily budgets; next step is a shared Redis Lua limiter).
- **Guardrails as defense-in-depth:** Heuristic guardrails block 64.5% of holdout attacks — the *hard* security boundary is always PostgreSQL `FORCE RLS`, SQL ACLs, and SHA-256 human approvals.
- **Docs:** [Case Study](docs/CASE_STUDY.md) · [Threat Model (29 threats)](docs/THREAT_MODEL.md) · [54+ ADRs](docs/DECISIONS.md) · [Deploy Guide](docs/DEPLOY.md) · [Load Test](docs/LOADTEST.md) · [Verification Ledger](docs/VERIFICATION.md) · [Security Policy](SECURITY.md)

---

Built by **M. Afaq Bhatti** ([@mafaqbhatti](https://github.com/mafaqbhatti)) · Released under the [Apache-2.0 License](LICENSE).
