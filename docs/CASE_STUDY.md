# Engineering Case Study: Taking Policy Copilot Platform Live

## 1. The Problem

Most LLM portfolio repositories stop at a local FastAPI script or a hosted chatbot wrapper. Turning an existing 12-layer reference backend into a publicly accessible, recruiter-ready live system introduces a distinct set of production engineering challenges:

1. **Public demo blast radius:** Anyone on the internet can hit the URL. Without persistent SQL quotas, output-token limits, body-size caps, a maintenance kill switch, and a hard provider spend cap, one automated loop can exhaust a personal API key overnight.
2. **Free-tier infrastructure physics:** Render free web services spin down after 15 minutes (~60 s cold start) and have ephemeral local disk; Supabase free projects pause after ~7 days of inactivity and cap storage at 500 MB. In-memory quotas, in-memory metrics, and naive SSE proxying break under these constraints.
3. **Database & identity boundaries:** Placing application tables in Supabase's `public` schema automatically exposes them to PostgREST unless explicitly locked down, and trusting client-editable `user_metadata` in Supabase JWTs creates a trivial privilege-escalation bug.
4. **Honest measurement:** Portfolio dashboards frequently hardcode fabricated latency or accuracy numbers, or blend synthetic health pings into real user telemetry.

## 2. Key Architectural Decisions

### Direct Browser -> Render SSE via `fetch` + `ReadableStream`
Browser `EventSource` cannot attach `Authorization: Bearer <jwt>` headers, and proxying SSE through Vercel serverless functions hits execution timeouts and adds buffering. The React frontend connects directly to Render over HTTPS with an explicit `AIPLATFORM_CORS_ORIGINS` allow-list (`allow_credentials=False`, no cookies, no `*` in prod) and parses typed SSE frames (`token`, `retract`, `warning`, `error`, `done`) via a custom `SseParser` over `response.body.getReader()`.

### Single-Source PostgreSQL DDL + Supabase Data API Lockdown
Rather than maintaining drifting Alembic scripts alongside runtime DDL, `src/aiplatform/db/postgres_ddl.py` renders an ordered list of idempotent SQL statements (`postgres_ddl_statements`) used by both `python -m aiplatform.cli init-db` and `supabase/migrations/0001_init.sql`, enforced by a byte-for-byte parity unit test (`tests/unit/test_init_db_and_ddl.py`). The migration:
- Creates `aiplatform_app` (`NOLOGIN`) and grants it to the login role so `SET LOCAL ROLE aiplatform_app` works inside every transaction.
- Enables and forces Row-Level Security (`FORCE ROW LEVEL SECURITY`) on all 16 tenant-scoped tables and makes `audit_log` append-only.
- Revokes all privileges on every application table from Supabase's `anon` and `authenticated` roles, verified by `scripts/check_supabase_security.py`.
- Guards against vector dimension drift at startup (`verify_embedding_dim`) and query time (`verify_embedding_vector_dim`).

### Supavisor Transaction Pooling Without Prepared-Statement Failures
Render web services connect to Supabase over IPv4 using Supavisor transaction mode (port 6543). Server-side prepared statements conflict with transaction multiplexing, so `AIPLATFORM_DB_POOLER_MODE=transaction` passes `prepare_threshold=None` to `psycopg` 3 while keeping `SET LOCAL ROLE` and `set_config('app.tenant_id', ..., true)` transaction-scoped. A single shared SQLAlchemy engine per FastAPI app prevents opening four separate pools against free-tier connection limits.

### Authoritative Role Claims via `public.profiles` + Asymmetric OIDC
In `supabase/migrations/0002_auth_hook.sql`, roles and `tenant_id` live in `public.profiles` (locked down from `anon`/`authenticated`, readable only by `supabase_auth_admin`). `public.custom_access_token_hook` injects `tenant_id`, `roles`, and `is_probe` into the signed JWT. `OidcAuthenticator` enforces asymmetric signing keys (`ES256`/`RS256` via JWKS), rejects legacy `HS256` tokens, ignores `user_metadata`, and fails closed when profile claims are missing.

### Bounded Async `request_metrics` + Honest Public Telemetry
To survive restarts without slowing down user requests, API routes enqueue aggregate-only `RequestMetricEvent` records (zero message text, zero `user_id`) into a bounded `asyncio.Queue`. Under overload, `put_nowait` drops immediately and increments `dropped_count`. `traffic_source` (`visitor` vs `probe`) is derived strictly from the signed JWT persona (`ctx.is_probe`), never from a client header. `/v1/public/stats` and `/v1/public/evals` are per-IP rate limited, cached ~60 s, return explicit `n = 0` / `null` empty states, and expose the negative-control proofs (26 leaks detected when ACL is deliberately widened; exit code 1 when system prompt rules are removed).

### Persistent Quotas, Usage Totals, and Demo Safety
`SqlQuotaStore` and `SqlUsageRecorder` are required in `env=prod` (startup fails if configured as `memory`), ensuring daily per-user and per-tenant token caps survive Render restarts and spin-downs. `AIPLATFORM_MAX_OUTPUT_TOKENS` caps model output tokens across chat, streaming, and agent calls, and `AIPLATFORM_DEMO_PAUSED=true` provides an instant HTTP 503 maintenance kill switch that keeps `/healthz` and `/v1/public/*` live.

## 3. Verification Discipline

Every local claim is verified by automated tests (`pytest`, `ruff`, offline eval gate, `tsc --noEmit`, `eslint`, WCAG AA contrast verification), while every dependency requiring live credentials or blocked on the local Windows host (`mypy`, `vitest`, `vite build`, Docker build, live Supabase/Render/LiteLLM calls) is explicitly marked `UNVERIFIED` in `docs/VERIFICATION.md` and mapped to an executable verification command in `docs/LIVE_VERIFICATION.md`.
