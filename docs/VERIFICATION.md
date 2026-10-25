# VERIFICATION

VERIFIED = run in the sandbox, with command and real result recorded. UNVERIFIED = written, not runnable here.

## Environment probe (Milestone 0)
| Item | Status | Command | Result |
|---|---|---|---|
| Python 3.12 available | VERIFIED | `which python3.12` | /usr/bin/python3.12 |
| uv available | VERIFIED | `uv --version` | uv 0.11.32 |
| Postgres 16 server binaries | VERIFIED | `ls /usr/lib/postgresql/16/bin` | initdb, pg_ctl, postgres present |
| pgvector install via apt | VERIFIED (failed) | `apt-get install -y postgresql-16-pgvector` | E: Unable to locate package |
| pgvector source build | VERIFIED (failed) | `apt-get install -y postgresql-server-dev-16` | E: Unable to locate package; headers missing |
| LiteLLM API surface | VERIFIED (read) | `python -c "import litellm,inspect; print(inspect.signature(litellm.acompletion))"` | acompletion(model, messages, tools, stream, timeout, ...) and aembedding exist in litellm 1.112.2 |

## Deliverables
| Deliverable | Status | Command | Result |
|---|---|---|---|
| Layer 01 gateway: types, LLMClient, FakeLLMProvider, price table | VERIFIED | `make check` | 41 passed, 4 deselected (live) |
| Layer 01 LLM contract suite on fake adapter | VERIFIED | `pytest tests/contract -q` | passes on fake |
| LiteLLM adapter (src/aiplatform/gateway/litellm_adapter.py) | UNVERIFIED | `pytest -m live tests/contract` | needs API keys; never run. Only signatures and exception classes were inspected. `# VERIFY:` on Retry-After header location |
| Layer 02 prompts: loader, sandboxed Jinja2, composer, snapshot, isolation tests | VERIFIED | `pytest tests/unit/test_prompts.py -q` | 15 passed |
| Non-streaming chat endpoint (fake provider) | VERIFIED | `uvicorn aiplatform.api.app:create_app --factory` then `curl -X POST /v1/chat` | HTTP 200, `"message":"FAKE: hello platform"`, prompt ids/versions/hash returned |
| Settings fail-fast | VERIFIED | `pytest tests/integration/test_chat_api.py -q` | bad prod/litellm configs raise ValidationError |
| scripts/make_zip.sh | VERIFIED | `bash scripts/make_zip.sh <scratch>/test.zip` | built 292K, no .venv/.env/pycache |
| scripts/verify_zip.sh | VERIFIED | `bash scripts/verify_zip.sh <scratch>/test.zip` | fresh venv, ruff, mypy, pytest all passed (41 passed) |
| GitHub Actions workflow | UNVERIFIED | n/a | cannot run in sandbox |
| Postgres + pgvector contract tests | UNVERIFIED | see probe table | pgvector not installable |
| Layer 04 streaming: typed events, ordering, heartbeats, backpressure, retract (sliding_window + buffered), mid-stream failure, cancellation | VERIFIED | `pytest tests/unit/test_streaming.py tests/integration/test_stream_api.py -q` | 19 + 5 tests pass, incl. real uvicorn HTTP disconnect cancelling upstream and persisting a `cancelled` partial run |
| SSE endpoint on a real server | VERIFIED | `uvicorn aiplatform.api.app:create_app --factory --port 8124` + `curl -N -X POST /v1/chat/stream` | 4 `token` events then `done` (status completed, usage present); `GET /` serves the chat page |
| Structured JSON logs + redaction, OTel spans (in-memory exporter) | VERIFIED | `pytest tests/unit/test_observability.py tests/unit/test_generations.py -q` | secrets/PII redacted; unknown log fields dropped; `chat.turn` and `llm.stream` spans with prompt hash, TTFT, state |
| Usage and cost accounting (estimate from config price table) | VERIFIED | `pytest tests/unit/test_streaming.py -q` | per-tenant totals; cost = tokens x configured price |
| Langfuse adapter (src/aiplatform/observability/langfuse_adapter.py) | UNVERIFIED | `pytest tests/unit/test_generations.py -q` | mapping tested against a stub client only; langfuse 5.3.0 signatures read; never sent to a Langfuse server. `# VERIFY:` on usage/cost key names |
| Minimal chat page (src/aiplatform/api/static/index.html) | UNVERIFIED (partly) | served by the real server (see above) | HTML served; the in-browser JS was not executed in the sandbox |
| Full suite after Milestone 1 | VERIFIED | `make check` | ruff clean, mypy strict clean (43 files), 79 passed, 4 deselected (live) |
| Knowledge repository contract suite on SQLite (upsert idempotency, ACL, tenant isolation, crafted-query leak tests, jobs) | VERIFIED | `pytest tests/contract/test_knowledge_contract.py -q` | 25 passed |
| Same contract suite on Postgres 16.15 (local server on port 54329, **float8/Python vector backend, no pgvector**) | VERIFIED (partial) | `AIPLATFORM_TEST_PG_DSN=postgresql+psycopg://postgres@127.0.0.1:54329/postgres pytest tests/contract -m "postgres or not postgres"` | 25 contract tests + 4 RLS tests passed on Postgres; ACL-in-SQL, tsvector full-text search and RLS exercised for real |
| Postgres RLS defense in depth | VERIFIED | `pytest tests/contract/test_postgres_rls.py` (same DSN) | raw SQL with no tenant predicate returns 0 rows with no tenant set, only own tenant when set; cross-tenant INSERT, UPDATE and DELETE blocked |
| pgvector path (`embedding_vec vector(n)`, HNSW index, `<=>` search, `_after_chunks` cast) | UNVERIFIED | n/a | extension not installable in the sandbox (`CREATE EXTENSION vector` fails: control file missing). Marked `# VERIFY:` |

