# OPEN QUESTIONS

Items that could not be verified or where requirements were ambiguous. Each `# VERIFY:` marker in the code is listed here.

## Q-001 pgvector in the sandbox
Postgres 16 is installed but pgvector is not installable here. The pgvector path (similarity search, HNSW index) is UNVERIFIED. Question for the user: is running the Postgres contract tests against your own server (with `vector`) acceptable as the verification route?

## Q-002 OTLP exporter
OpenTelemetry tracing works with any `SpanExporter`; only the in-memory exporter is exercised. The OTLP exporter package is not a dependency yet. Question for the user: which collector/backend do you use (so the right exporter can be added and verified on your side)?

## Q-003 Langfuse
The Langfuse adapter was checked only against langfuse 5.3.0 signatures and a stub. Usage/cost key names and how to link to the OTel trace id need a live check.

## Q-004 Postgres tests need a server
The Postgres contract tests only run when `AIPLATFORM_TEST_PG_DSN` is set. In the sandbox a throwaway PostgreSQL 16 was started with initdb/pg_ctl (no pgvector). Anyone running them must point the DSN at a database where the tests may create schemas and the `aiplatform_app` role.

## VERIFY markers
- src/aiplatform/db/postgres_ddl.py: pgvector column dimension and HNSW index creation
- src/aiplatform/retrieval/postgres_repo.py: `<=>` cosine search and JSON-to-vector cast
- src/aiplatform/gateway/litellm_adapter.py: Retry-After header location on litellm exceptions
- src/aiplatform/observability/langfuse_adapter.py: usage_details / cost_details key names; latency and TTFT carried in metadata
