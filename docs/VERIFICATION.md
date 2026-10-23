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
