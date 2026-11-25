# Live Verification Checklist

Every item below was written and tested against local fakes/SQLite or syntax-checked, and remains **UNVERIFIED** against live external services (or blocked locally by Windows Application Control / missing Docker daemon) until you execute the command listed and record the real output.

| # | UNVERIFIED Item | Command to Verify | Where to Record Result |
|---|---|---|---|
| 1 | `mypy --strict` across `src/` | `uv run mypy` (or GitHub Actions `ci.yml` `backend` job on `ubuntu-latest`) | `docs/VERIFICATION.md` |
| 2 | Frontend `vitest run` & `vite build` (plus production bundle size) | `cd web && npm ci && npm run test && npm run build` (or GitHub Actions `ci.yml` `web` job) | `docs/VERIFICATION.md` |
| 3 | Desktop (1280×800) & Mobile (360×800) browser screenshots | Run frontend against API, capture screenshots of Assistant, Trust Console, and Approvals, save to `docs/screenshots/` | `docs/screenshots/` + `README.md` |
| 4 | Production `Dockerfile` build & container boot | `docker build -t policy-copilot-platform:ci .` (or GitHub Actions `ci.yml` `docker` job) | `docs/VERIFICATION.md` |
| 5 | PostgreSQL + `pgvector` HNSW index, `<=>` search, and RLS contract tests | `AIPLATFORM_TEST_PG_DSN=<pg-dsn> pytest -m postgres -q` | `docs/VERIFICATION.md` + remove `# VERIFY:` in `postgres_ddl.py` & `postgres_repo.py` |
| 6 | Supavisor transaction-mode pooling (`prepare_threshold=None`) + `SET LOCAL ROLE aiplatform_app` | Run `python scripts/smoke_live.py` against Render -> Supabase port 6543 | `docs/VERIFICATION.md` + `docs/OPEN_QUESTIONS.md` |
| 7 | Supabase Data API lockdown (`anon`/`authenticated` revoked on all app tables + `profiles`) | `python scripts/check_supabase_security.py` | `docs/VERIFICATION.md` |
| 8 | Supabase Auth asymmetric signing keys + `custom_access_token_hook` + `seed_supabase_demo.py` | `python scripts/seed_supabase_demo.py` followed by `python scripts/smoke_live.py` | `docs/VERIFICATION.md` |
| 9 | Real LiteLLM 3-tier chat, streaming, embeddings, Retry-After normalization, and live RAG sweep | `make eval-live` (writes `evals/reports/live/<date>.json`) + `pytest -m live tests/contract -q` | Commit `evals/reports/live/<date>.json` + run `python scripts/render_readme_metrics.py` |
| 10 | Live end-to-end deployment smoke test (health, auth, citations, exec ACL hiding, injection block, approval flow, CORS, stats) | `python scripts/smoke_live.py` | `docs/VERIFICATION.md` |
| 11 | Live cold-start + probe load ramp | `python scripts/loadtest_live.py` (writes `docs/metrics/loadtest_<date>.json`) | Commit `docs/metrics/loadtest_<date>.json` + run `python scripts/render_readme_metrics.py` |
| 12 | GitHub Actions workflows (`ci.yml`, `deploy.yml`, `keepwarm.yml`, `probe.yml`) | Push branch / merge to `main` and trigger `workflow_dispatch` on GitHub | `docs/VERIFICATION.md` |
