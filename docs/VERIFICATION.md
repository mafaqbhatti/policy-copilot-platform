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
(filled as milestones complete)
