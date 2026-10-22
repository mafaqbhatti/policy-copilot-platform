# DECISIONS

Format: what, why, alternatives.

## D-001 Package name `aiplatform`
- What: top-level package is `aiplatform` under `src/`.
- Why: the spec forbids `platform`, which shadows the standard library.
- Alternatives: `ai_platform`, `llmplatform`.

## D-002 Postgres probe outcome and Postgres adapter strategy
- What: Postgres 16.15 server binaries exist in the sandbox, but pgvector cannot be installed (no apt package `postgresql-16-pgvector`, no `postgresql-server-dev-16` for a source build). The Postgres adapter is written against pgvector and marked UNVERIFIED; its contract tests are skipped unless `AIPLATFORM_TEST_PG_DSN` points to a server with the `vector` extension.
- Why: rule 15 says never describe unrunnable work as working.
- Alternatives: run Postgres without pgvector and compute cosine in SQL arrays (would verify ACL-in-SQL and full-text, but not the production vector path). May be revisited in Milestone 2; any such partial run will be recorded precisely in VERIFICATION.md.

## D-003 Python interpreter
- What: use /usr/bin/python3.12 for the project venv (system default is 3.13).
- Why: spec requires Python 3.12.
- Alternatives: uv-managed Python download.
