# GitHub Repository Polish & `v1.0.0` Release Checklist

Run through this checklist once you merge `live-deploy` into `main` and complete live verification (`docs/LIVE_VERIFICATION.md`).

## 1. Repository Settings (GitHub -> Settings / About)

- **Description (<= 160 chars):**
  `Multi-tenant LLM platform proving production controls: SQL-enforced RBAC RAG, SHA-256 human approvals, guardrails, live metrics & eval gates.`
- **Website URL:** `https://<your-app>.vercel.app`
- **Topics:**
  `llm`, `rag`, `fastapi`, `react`, `typescript`, `postgresql`, `pgvector`, `row-level-security`, `supabase`, `litellm`, `mcp`, `guardrails`, `rbac`, `human-in-the-loop`, `llm-evaluation`, `ai-engineering`
- **Pin repository** on your GitHub profile with the short pitch above.
- **Enable GitHub Security Advisories** (Security -> Vulnerability reporting) to match `SECURITY.md`.
- **Replace live URL placeholders** in `README.md` with your real Vercel and Render URLs, add real browser screenshots to `docs/screenshots/`, and run `python scripts/render_readme_metrics.py` after committing `evals/reports/live/<date>.json` and `docs/metrics/loadtest_<date>.json`.

## 2. Draft Release Notes (`v1.0.0`)

```markdown
## Policy Copilot Platform v1.0.0 — Live Portfolio Release

Production-hardened deployment of the 12-layer Policy Copilot Platform reference architecture across Vercel (React + TypeScript), Render (FastAPI), Supabase (PostgreSQL + pgvector + RLS + Auth), and LiteLLM.

### Highlights
- **Hardened FastAPI Backend:** Explicit CORS allow-list (no wildcard/cookies in prod), trusted proxy headers, security headers + HSTS, streaming-safe 1 MiB body size limit, Supavisor transaction-mode pooler options (`prepare_threshold=None`), persistent `SqlQuotaStore` and `SqlUsageRecorder`, output-token caps, and `AIPLATFORM_DEMO_PAUSED` kill switch.
- **Single-Source Postgres Schema & Supabase Security:** Idempotent `python -m aiplatform.cli init-db` and byte-identical `supabase/migrations/0001_init.sql` with `pgvector`, `FORCE ROW LEVEL SECURITY`, append-only `audit_log`, `embedding_dim` mismatch fail-fast, and `anon`/`authenticated` Data API lockdown verified by `scripts/check_supabase_security.py`.
- **Asymmetric OIDC Identity:** `supabase/migrations/0002_auth_hook.sql` (`profiles` + `custom_access_token_hook`), `scripts/seed_supabase_demo.py` (4 demo personas + dedicated probe user), and admin-only `POST /v1/admin/demo/reset`.
- **Real Model Path & Honest Telemetry:** LiteLLM 3-tier + fallback + embedding wiring, `make eval-live` dated report writer with retrieval sweep and negative controls, bounded async `request_metrics` writer separating `visitor` vs `probe` traffic, and rate-limited `/v1/public/stats` + `/v1/public/evals`.
- **React + TypeScript Frontend (`web/`):** Five screens (Assistant with `fetch` SSE streaming & Role Redaction Bar, Approvals & Runs with SHA-256 `args_hash`, Trust Console red-team runner & 3-persona Role-Diff, Live Metrics & Evals with honest `n=0` empty states, and 12-Layer Architecture ledger), WCAG AA verified contrast, and cold-start wake UX.
- **CI/CD & Live Verification Kit:** `render.yaml`, `web/vercel.json`, GitHub Actions (`ci.yml`, `deploy.yml`, `keepwarm.yml`, `probe.yml`), `docs/DEPLOY.md`, `scripts/smoke_live.py`, `scripts/loadtest_live.py`, `scripts/render_readme_metrics.py`, and `docs/LIVE_VERIFICATION.md`.
```
