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

## D-004 Dev-only header authentication until Milestone 4
- What: Milestone 0 authenticates with X-Tenant-Id / X-User-Id / X-Roles headers (`DevHeaderAuthenticator`). When env=prod the app uses `RejectAllAuthenticator` (401 for everything) until the OIDC authenticator lands.
- Why: the request context (tenant, user, roles, trace id) must exist from day one, but JWT validation is layer 07. Failing closed in prod avoids shipping a trust-the-header path.
- Alternatives: build JWT validation first (reorders milestones); no auth at all (violates tenant-from-day-one).

## D-005 Untrusted context goes in a separate user-role message
- What: retrieved text, memory and tool output are wrapped in `<untrusted_context>` delimiters (look-alikes neutralized) and sent as non-system messages; the system layer holds only platform policy, tenant config and the task prompt.
- Why: spec says user input is never concatenated into the system layer; keeping untrusted data out of it also stops it from inheriting system authority.
- Alternatives: a second system message (gives data system-level authority in some providers).

## D-006 Pydantic ValidationError for bad settings
- What: invalid settings raise pydantic `ValidationError` (a `ValueError`) from the validator; `ConfigError` is used for checks outside pydantic (e.g. missing price table file).
- Why: simplest fail-fast path; app creation never succeeds with bad config.
- Alternatives: wrap every error in ConfigError.
