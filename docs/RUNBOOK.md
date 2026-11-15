# RUNBOOK

Commands marked (verified) were run in the build sandbox; see `docs/VERIFICATION.md`. Container,
Keycloak, Grafana and live-provider steps are UNVERIFIED.

## Start

| Mode | How |
|---|---|
| Dev, no key (verified) | `cp .env.example .env && make install && make run` (SQLite in `./data`, demo model, header auth) |
| Production-like database | set `AIPLATFORM_DB_URL=postgresql+psycopg://...`; the schema and row level security are created on first start (a role that can create schemas/extensions is needed once; the app then runs as `aiplatform_app`). pgvector must be installed for vector search (UNVERIFIED; without it the Postgres adapter falls back to computing similarity in Python) |
| Containers (UNVERIFIED) | `docker compose up --build`; add `--profile oidc` for Keycloak. Compose file passed `docker compose config`; no images were built (no Docker daemon in the sandbox) |

### PostgreSQL connection pooler modes (Render + Supabase)
`AIPLATFORM_DB_POOLER_MODE` configures how SQLAlchemy + psycopg3 connect:

| Mode | Typical port | Prepared statements | When to use |
|---|---|---|---|
| `direct` | 5432 (direct host) | Enabled (`prepare_threshold=5`) | Local Postgres, migrations (`init-db`), and `seed-demo` (note: Supabase direct connections are IPv6-only on free tier unless IPv4 add-on is enabled). |
| `session` | 5432 (Supavisor session pooler) | Enabled | Low-concurrency IPv4 workloads where each pooled client holds one backend session. |
| `transaction` | 6543 (Supavisor transaction pooler) | Disabled (`prepare_threshold=None`) | **Recommended for Render web service -> Supabase**: IPv4-compatible, supports connection multiplexing, and safe with `SET LOCAL ROLE aiplatform_app` + `set_config('app.tenant_id', ..., true)` because both are transaction-scoped. |

Set `AIPLATFORM_DB_SSLMODE=require` (enforced by startup validation for Postgres in `env=prod`), `AIPLATFORM_DB_POOL_SIZE=5`, `AIPLATFORM_DB_MAX_OVERFLOW=5`, `AIPLATFORM_DB_POOL_RECYCLE_S=1800`, and `AIPLATFORM_DB_CONNECT_TIMEOUT_S=10`. Live Supavisor transaction-mode pooling is UNVERIFIED until run against a real Supabase project (see `docs/LIVE_VERIFICATION.md`).

### Going to production, checklist
1. `AIPLATFORM_ENV=prod`. The app then refuses dev header auth, the fake and demo providers, and placeholder model ids.
2. `AIPLATFORM_AUTH_MODE=oidc` with `AIPLATFORM_OIDC_ISSUER`, `..._AUDIENCE`, `..._JWKS_URL`; map your IdP roles with `AIPLATFORM_OIDC_ROLE_MAP` (JSON). The token must carry the tenant (`tenant_id`) and role (`roles`) claims, or change `AIPLATFORM_OIDC_TENANT_CLAIM` / `..._ROLES_CLAIM`.
3. `AIPLATFORM_LLM_PROVIDER=litellm`, the three tier model ids (`AIPLATFORM_MODEL_FAST/STANDARD/STRONG`), an embedding model and its size (`AIPLATFORM_EMBEDDING_MODEL`, `AIPLATFORM_EMBEDDING_DIM`; must match the vector column), provider keys in the variables LiteLLM expects, and your own price table (`config/prices.example.yaml`) if you want cost estimates.
4. Set `AIPLATFORM_METRICS_TOKEN` (otherwise `/metrics` returns 404 in prod).
5. Replace in-process limits for multi-replica deployments (Q-009): the rate limiter is per process.
6. Put TLS and a request-size limit in front (reverse proxy); the app does not terminate TLS.
7. Run `make eval` with your own corpus and questions before and after every prompt, model or guardrail change.

### Switching to Supabase Auth (UNVERIFIED live)
1. Apply `supabase/migrations/0001_init.sql` and `supabase/migrations/0002_auth_hook.sql`.
2. In Supabase Dashboard -> **Authentication -> Settings -> JWT Keys**, switch the project to asymmetric signing keys (`ES256` or `RS256`). The platform intentionally rejects legacy `HS256` shared-secret tokens to prevent algorithm-confusion attacks.
3. In Supabase Dashboard -> **Authentication -> Hooks**, enable the **Customize Access Token (JWT) Claims** hook pointing at `public.custom_access_token_hook`.
4. Disable public sign-ups in **Authentication -> Providers -> Email** (demo users are provisioned by `scripts/seed_supabase_demo.py`).
5. Configure the API with:
   - `AIPLATFORM_AUTH_MODE=oidc`
   - `AIPLATFORM_OIDC_ISSUER=https://<project-ref>.supabase.co/auth/v1`
   - `AIPLATFORM_OIDC_AUDIENCE=authenticated`
   - `AIPLATFORM_OIDC_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`
   - `AIPLATFORM_OIDC_TENANT_CLAIM=app_metadata.tenant_id` (or top-level `tenant_id`)
   - `AIPLATFORM_OIDC_ROLES_CLAIM=app_metadata.roles` (or top-level `roles`)
   - `AIPLATFORM_OIDC_PROBE_CLAIM=app_metadata.is_probe` (or top-level `is_probe`)

### Switching to Keycloak (UNVERIFIED)
`docker compose --profile oidc up`, then give the `api` service these variables: `AIPLATFORM_AUTH_MODE=oidc`,
`AIPLATFORM_OIDC_ISSUER=http://localhost:8080/realms/aiplatform` (must equal the token's `iss`),
`AIPLATFORM_OIDC_AUDIENCE=aiplatform`,
`AIPLATFORM_OIDC_JWKS_URL=http://keycloak:8080/realms/aiplatform/protocol/openid-connect/certs`.
The sample realm (`deploy/keycloak/aiplatform-realm.json`) defines client `aiplatform-api`, users
alice, bob, erin (exec), ivy (it-agent) and ada (tenant-admin) with a demo password, and mappers that add
the audience, a fixed `tenant_id=acme` claim and the realm roles as `roles`. Get a token with the password
grant at `/realms/aiplatform/protocol/openid-connect/token` and send it as `Authorization: Bearer`. The
validation code is tested against locally generated keys only (`tests/security/test_oidc.py`); nothing was
checked against a running Keycloak, including the realm file's field names.

## Health and shutdown
- `GET /healthz`: process is up (never touches dependencies). Use for liveness.
- `GET /readyz`: database and tool servers reachable. 503 on failure or while draining. Use for readiness.
- On SIGTERM the replica reports `draining`, refuses new work with 503, waits up to
  `AIPLATFORM_SHUTDOWN_GRACE_S` (default 15 s) for in-flight requests, then exits (verified with a real
  process). Set the orchestrator's termination grace period above that value and add a short pre-stop
  delay so the load balancer sees not-ready first. Streams longer than the grace period are cut.

## Operations (tenant admin role, `/v1/admin/*`)
| Task | Call |
|---|---|
| Load or refresh documents | `POST /v1/admin/ingest {"path": "<folder under AIPLATFORM_INGEST_ROOT>"}` then `GET /v1/admin/ingest/{job_id}`. The folder needs an `acl.yaml`. Quarantined (poisoned) documents are listed by rule id, never by text |
| Same from a shell | `python -m aiplatform.cli ingest <folder> --tenant <id>` |
| Audit trail | `GET /v1/admin/audit?action=&limit=`; `GET /v1/admin/audit/export?max_rows=` (NDJSON, itself audited) |
| Spend | `GET /v1/admin/usage` (tenant tokens today vs. `AIPLATFORM_TENANT_DAILY_TOKEN_BUDGET`) |
| Erase a user | `DELETE /v1/admin/users/{id}/data` (keeps tickets and audit rows by design, D-046; skips runs that are still active and reports them) |
| Age-based purge | `POST /v1/admin/retention/purge {"days": N}` |
| Shared facts | `POST /v1/admin/memory/tenant-facts` (read-only for employees, checked by the fact guard) |

## Alerts to start with (Prometheus names are in `deploy/grafana/aiplatform.json`)
Rising `5xx` rate; `llm_unavailable` (503) responses; circuit breakers open; fallback use; retrieval
degraded warnings; guardrail block rate jump or collapse; approvals older than their expiry;
cost per tenant against budget; p95 latency per layer span. Thresholds are yours to set: none were
tuned against real traffic.

## Incidents
| Symptom | First checks |
|---|---|
| Answers say "I don't know" for everything | `/readyz`; was the corpus ingested for this tenant (`/v1/admin/ingest` job status); `AIPLATFORM_RETRIEVAL_MIN_SCORE` too high for your embedding model; retrieval degraded warning in responses |
| 503 `llm_unavailable` | breaker state and provider status; fallback chains `AIPLATFORM_MODEL_FALLBACKS_*`; retries are bounded by `AIPLATFORM_RETRY_TOTAL_DEADLINE_S` |
| 429 for one user | per-user bucket or daily quota (`AIPLATFORM_RATE_LIMIT_*`, `AIPLATFORM_DAILY_TOKEN_QUOTA`); for a whole tenant, the tenant budget |
| Approval stuck | `GET /v1/approvals` (needs the approver role); expired approvals must be re-requested; runs in `indeterminate` are never retried automatically: check the ticket system by hand, then decide |
| Suspected leak | export the audit trail, find the `guardrail.*` and `tool.invoke` rows by trace id, check `make eval` leakage suite (`leak_count` must be 0), rotate any exposed key |

## Eval gate
`make eval` exits non-zero if a suite falls under `evals/thresholds.yaml` or regresses against
`evals/baselines/offline.json`. Offline numbers use the fake model and hash embedder and say nothing
about a real model; run the `live` marker tests and your own datasets for that.
