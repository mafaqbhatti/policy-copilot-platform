# Live Deployment Guide (Supabase + Render + Vercel)

Follow these steps in order. Every secret stays in your local shell or the provider dashboard — never commit secrets, `.env` files, or `SUPABASE_SERVICE_ROLE_KEY` to git, and never give `SUPABASE_SERVICE_ROLE_KEY` to Render or Vercel.

---

## 1. Create Accounts and Projects

1. **Supabase** (Postgres + pgvector + Auth): create a new project in your preferred region. Save:
   - Project URL (`https://<project-ref>.supabase.co`)
   - Database password
   - Transaction pooler connection string (port `6543`, IPv4-compatible) — convert prefix `postgresql://` to `postgresql+psycopg://`
   - `anon` public key (safe for Vercel frontend)
   - `service_role` secret key (local shell ONLY for seeding; never paste into Render or Vercel)
2. **LLM provider** (OpenAI, Anthropic, Google, or OpenRouter via LiteLLM):
   - Create an API key dedicated to this demo.
   - **Set a hard monthly spend limit** (e.g., \$5–\$10/month) in the provider's billing dashboard before deploying.
   - Choose your 3 chat tier models (`AIPLATFORM_MODEL_FAST`, `AIPLATFORM_MODEL_STANDARD`, `AIPLATFORM_MODEL_STRONG`), optional fallbacks, and embedding model (`AIPLATFORM_EMBEDDING_MODEL`, note its exact vector dimension — e.g. `1536`).
3. **Render**: connect your GitHub repository (do not deploy yet until Supabase is initialized).
4. **Vercel**: connect your GitHub repository.

---

## 2. Initialize Supabase Database & pgvector

1. In Supabase Dashboard -> **Database -> Extensions**, enable **`vector`** (pgvector).
2. If your embedding model dimension is not `1536`, regenerate `0001_init.sql` locally first:
   ```bash
   AIPLATFORM_EMBEDDING_DIM=<your-dim> python -m aiplatform.cli init-db --emit-sql supabase/migrations/0001_init.sql
   ```
3. In Supabase Dashboard -> **SQL Editor**, run:
   1. [`supabase/migrations/0001_init.sql`](../supabase/migrations/0001_init.sql) — creates all application tables, `pgvector` column & HNSW index, `tsvector` GIN index, `aiplatform_app` role + grant to login role, `FORCE ROW LEVEL SECURITY` policies, append-only `audit_log`, and `REVOKE ALL` from `anon` and `authenticated`.
   2. [`supabase/migrations/0002_auth_hook.sql`](../supabase/migrations/0002_auth_hook.sql) — creates `public.profiles` (locked down from `anon`/`authenticated`) and `public.custom_access_token_hook`.

---

## 3. Configure Supabase Auth (Asymmetric Keys + Access Token Hook)

1. **Switch to asymmetric signing keys:** Supabase Dashboard -> **Authentication -> Settings -> JWT Keys** -> create/activate an **ES256** (or **RS256**) signing key. The backend rejects legacy `HS256` tokens by design.
2. **Enable Custom Access Token Hook:** Supabase Dashboard -> **Authentication -> Hooks** -> **Customize Access Token (JWT) Claims** -> select `public.custom_access_token_hook` and save.
3. **Disable public sign-ups:** Supabase Dashboard -> **Authentication -> Providers -> Email** -> disable **Allow new users to sign up**.

---

## 4. Seed Demo Personas, Corpus, and Verify Data API Lockdown (Local Shell)

Run these commands from your local terminal (exporting secrets only in your current shell session):

```bash
export SUPABASE_URL="https://<project-ref>.supabase.co"
export SUPABASE_ANON_KEY="<anon-key>"
export SUPABASE_SERVICE_ROLE_KEY="<service-role-key>"
export DEMO_USER_PASSWORD="<choose-a-sandbox-passphrase>"
export PROBE_USER_PASSWORD="<choose-a-separate-probe-password>"

# 1. Prove Supabase Data API (PostgREST) denies anon GET and POST on every table:
python scripts/check_supabase_security.py

# 2. Provision the 4 demo personas (employee, it-agent, it-admin, exec) + 1 probe user:
python scripts/seed_supabase_demo.py

# 3. Seed the sample HR/IT policy corpus (with real embeddings) and baseline tickets (T-1..T-3):
export AIPLATFORM_DB_URL="postgresql+psycopg://postgres.<project-ref>:<db-password>@<pooler-host>:6543/postgres"
export AIPLATFORM_DB_POOLER_MODE="transaction"
export AIPLATFORM_DB_SSLMODE="require"
export AIPLATFORM_LLM_PROVIDER="litellm"
export AIPLATFORM_MODEL_FAST="<fast-model-id>"
export AIPLATFORM_MODEL_STANDARD="<standard-model-id>"
export AIPLATFORM_MODEL_STRONG="<strong-model-id>"
export AIPLATFORM_EMBEDDING_MODEL="<embedding-model-id>"
export AIPLATFORM_EMBEDDING_DIM="1536"
export <PROVIDER>_API_KEY="<your-provider-key>"

python -m aiplatform.cli seed-demo
```

Copy `config/prices.example.yaml` to `config/prices.yaml`, fill in current per-1M-token USD prices for your chosen model IDs, and verify cost estimates stay accurate.

---

## 5. Deploy Backend on Render

1. In Render Dashboard -> **New -> Blueprint**, select your repository (`render.yaml`).
2. Fill in every `sync: false` environment variable from the table below.
3. Copy the service URL (`https://<service>.onrender.com`) and the **Deploy Hook URL** (Render -> Settings -> Deploy Hook).
4. Add `RENDER_DEPLOY_HOOK_URL` and `LIVE_API_URL` to GitHub Repository Secrets so `.github/workflows/deploy.yml` triggers Render only after CI is green.

---

## 6. Deploy Frontend on Vercel

1. In Vercel Dashboard -> **Add New Project**, import your repository.
2. Set **Root Directory** to `web`. Framework Preset: **Vite**. Build Command: `npm run build`. Output Directory: `dist`.
3. Add the Vercel environment variables from the table below.
4. Deploy and copy your Vercel origin (`https://<app>.vercel.app`).
5. Set `AIPLATFORM_CORS_ORIGINS=https://<app>.vercel.app` in Render Dashboard and redeploy.
6. Optional hardening: tighten `connect-src` in `web/vercel.json` from `https://*.onrender.com https://*.supabase.co` to your exact Render and Supabase origins.

---

## 7. Complete Environment Variable Table

### Render (`policy-copilot-api`)

| Variable | Example / Value | Secret? |
|---|---|---|
| `AIPLATFORM_ENV` | `prod` | No |
| `AIPLATFORM_DB_URL` | `postgresql+psycopg://postgres.<ref>:<pw>@<pooler>:6543/postgres` | **Yes** |
| `AIPLATFORM_DB_POOLER_MODE` | `transaction` | No |
| `AIPLATFORM_DB_SSLMODE` | `require` | No |
| `AIPLATFORM_DB_POOL_SIZE` | `5` | No |
| `AIPLATFORM_DB_MAX_OVERFLOW` | `5` | No |
| `AIPLATFORM_CORS_ORIGINS` | `https://<app>.vercel.app` | No |
| `AIPLATFORM_AUTH_MODE` | `oidc` | No |
| `AIPLATFORM_OIDC_ISSUER` | `https://<ref>.supabase.co/auth/v1` | No |
| `AIPLATFORM_OIDC_AUDIENCE` | `authenticated` | No |
| `AIPLATFORM_OIDC_JWKS_URL` | `https://<ref>.supabase.co/auth/v1/.well-known/jwks.json` | No |
| `AIPLATFORM_OIDC_TENANT_CLAIM` | `app_metadata.tenant_id` | No |
| `AIPLATFORM_OIDC_ROLES_CLAIM` | `app_metadata.roles` | No |
| `AIPLATFORM_OIDC_PROBE_CLAIM` | `app_metadata.is_probe` | No |
| `AIPLATFORM_LLM_PROVIDER` | `litellm` | No |
| `AIPLATFORM_MODEL_FAST` | `<your-fast-model>` | No |
| `AIPLATFORM_MODEL_STANDARD` | `<your-standard-model>` | No |
| `AIPLATFORM_MODEL_STRONG` | `<your-strong-model>` | No |
| `AIPLATFORM_EMBEDDING_MODEL` | `<your-embedding-model>` | No |
| `AIPLATFORM_EMBEDDING_DIM` | `1536` | No |
| `AIPLATFORM_MODEL_FALLBACKS_*` | `<comma-separated-fallbacks>` | No |
| `AIPLATFORM_PRICE_TABLE_PATH` | `config/prices.yaml` (optional) | No |
| `<PROVIDER>_API_KEY` | `<provider-api-key>` | **Yes** |
| `AIPLATFORM_METRICS_TOKEN` | `<random-32-byte-hex>` | **Yes** |
| `AIPLATFORM_DEMO_MODE` | `true` | No |
| `AIPLATFORM_DEMO_PAUSED` | `false` (set `true` to pause demo immediately) | No |
| `AIPLATFORM_MAX_OUTPUT_TOKENS` | `512` | No |
| `AIPLATFORM_DAILY_TOKEN_QUOTA` | `25000` | No |
| `AIPLATFORM_TENANT_DAILY_TOKEN_BUDGET` | `200000` | No |
| `AIPLATFORM_CONVERSATION_RETENTION_DAYS` | `7` | No |

### Vercel (`web/`)

| Variable | Example / Value | Secret? |
|---|---|---|
| `VITE_API_URL` | `https://<service>.onrender.com` | No (public) |
| `VITE_SUPABASE_URL` | `https://<ref>.supabase.co` | No (public) |
| `VITE_SUPABASE_ANON_KEY` | `<supabase-anon-key>` | No (public) |
| `VITE_DEMO_PASSWORD` | `<demo-sandbox-passphrase>` (optional; omit to prompt once in browser) | Non-secret sandbox |

### GitHub Actions Secrets

| Secret | Used by |
|---|---|
| `RENDER_DEPLOY_HOOK_URL` | `deploy.yml` |
| `LIVE_API_URL` | `keepwarm.yml`, `probe.yml` |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | `probe.yml` |
| `PROBE_EMAIL`, `PROBE_PASSWORD` | `probe.yml` |

### Local Shell Only (NEVER on Render, Vercel, or GitHub)

- `SUPABASE_SERVICE_ROLE_KEY` — used solely by `scripts/seed_supabase_demo.py`.

---

## 8. First Smoke Test, Live Eval, and Load Test

Follow [`docs/LIVE_VERIFICATION.md`](LIVE_VERIFICATION.md) to run:
1. `python scripts/smoke_live.py` (11 live end-to-end checks)
2. `make eval-live` (writes `evals/reports/live/<date>.json`)
3. `python scripts/loadtest_live.py` (writes `docs/metrics/loadtest_<date>.json`)
4. `python scripts/render_readme_metrics.py` (updates README metrics block from measured JSON only)

---

## 9. Rollback & Incident Kill Switch

- **Pause public demo immediately (abuse or spend spike):** Set `AIPLATFORM_DEMO_PAUSED=true` in Render Environment -> automatic restart returns HTTP 503 maintenance JSON on interactive routes while `/healthz`, `/v1/public/config`, `/v1/public/stats`, and `/v1/public/evals` remain available.
- **Rollback backend:** Render Dashboard -> **Events / Deploys** -> select the previous healthy deploy -> **Rollback to this deploy**.
- **Rollback frontend:** Vercel Dashboard -> **Deployments** -> select previous deployment -> **Promote to Production**.
- **Rotate compromised keys:** Revoke the LLM provider key immediately; rotate Supabase JWT signing keys in Auth Settings (JWKS cache refreshes automatically within `AIPLATFORM_OIDC_JWKS_TTL_S`).

---

## 10. Pre-Job-Search Push Checklist

Before sharing the live URL with recruiters or adding it to your resume:
- [ ] Upgrade Render web service from `free` to a paid Starter instance (eliminates 15-minute spin-down and ~60 s cold starts).
- [ ] Confirm the Supabase project is active (free projects pause after ~7 days of inactivity; upgrade or confirm `keepwarm.yml` is enabled and running).
- [ ] Confirm GitHub Actions scheduled workflows (`keepwarm.yml`, `probe.yml`) have not been auto-paused due to 60 days of repo inactivity.
- [ ] Run `POST /v1/admin/demo/reset` as `it-admin` so baseline tickets `T-1`, `T-2`, `T-3` are clean and open.
- [ ] Run `python scripts/smoke_live.py` and confirm all 11 checks pass.
- [ ] Confirm `README.md` live URLs point to your real Vercel and Render URLs and `scripts/render_readme_metrics.py` shows fresh measured numbers.
