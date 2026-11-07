# PLAN

(Project name: Policy Copilot Platform, see D-054. Python package: `aiplatform`.)

## Scope restatement
Build an open-source, self-hostable reference platform for running a production LLM assistant safely, implementing 12 layers (API call, system prompt, RAG, streaming, memory, MCP tools, RBAC + OAuth, human approval, guardrails, cache + router, fallback, observability + evals).

Reference use case (drives all tests and evals): an internal company assistant that answers HR/IT policy questions from company documents with citations, and uses ticketing tools (read; create/update; close/delete with human approval).

Non-goals for v1: training or fine-tuning, polished UI, Kubernetes, multi-agent orchestration, voice or image input.

## Assumptions
- Work happens in the claude.ai sandbox: no Docker, no API keys, network only to package hosts.
- Dev adapters (SQLite, in-memory cache, local RSA keys + mock JWKS, in-memory OTel, regex PII) are used by tests and the quickstart. Production adapters (Postgres + pgvector, Redis, Keycloak/OIDC, Langfuse, Presidio, LiteLLM) are written behind the same interfaces and verified only where the sandbox allows.
- Model IDs, prices and limits come from config/env only.
- Package name is `aiplatform` (not `platform`).

## Sandbox probe results (Milestone 0)
- Python 3.12 is at /usr/bin/python3.12 (default python3 is 3.13); uv 0.11.32, git 2.43, make, gcc present.
- PostgreSQL 16.15 server and client binaries are installed under /usr/lib/postgresql/16/bin.
- pgvector: `apt-get install postgresql-16-pgvector` fails (package not found); a source build needs `postgresql-server-dev-16`, also not found. pgvector therefore cannot be installed. See DECISIONS.md and OPEN_QUESTIONS.md.

## Main risks
1. Scope is very large for the sandbox limits (300 s per bash call, possible resets): mitigate with small commits, STATUS.md ticking, WIP copies.
2. Unverifiable pieces (Docker, Keycloak, Langfuse, Grafana, GitHub Actions, live providers, pgvector): isolate behind interfaces, mark UNVERIFIED / `# VERIFY:`.
3. Library API drift (LiteLLM, MCP SDK, OpenTelemetry): read the installed source before use.
4. Security-critical logic (ACL in SQL, approval hash binding, JWT validation, cache keys) needs tests that actually attack it.

## Task checklist
The authoritative checklist lives in docs/STATUS.md.
