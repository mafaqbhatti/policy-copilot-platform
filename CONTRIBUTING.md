# Contributing

## Setup
Python 3.12 and uv. `make install`, then `make check` must pass before every commit.

## Rules this project holds itself to
- **No invented APIs, flags, model ids or prices.** Check the installed version. If something cannot
  be verified here, put it behind an interface, mark the code `# VERIFY:` and add it to
  `docs/OPEN_QUESTIONS.md`.
- **Nothing is claimed that was not run.** Record commands and real results in `docs/VERIFICATION.md`
  and mark them VERIFIED or UNVERIFIED.
- **No hidden stubs.** Unfinished code raises `NotImplementedError` and is listed in `docs/STATUS.md`.
- **No hardcoded model ids or prices**; they come from settings or `.env`.
- **Tests need no API keys.** Use `FakeLLMProvider`. Live tests carry `@pytest.mark.live`.
- **Every tenant-scoped table and query carries `tenant_id`.** Any new store needs a contract test that
  runs on SQLite and PostgreSQL, including a cross-tenant case.
- **Never log secrets, tokens or raw PII.** Audit rows hold ids and rule names, not message text.
- A new threat or defence gets a row in `docs/THREAT_MODEL.md` with a test path; a test asserts every
  path listed there exists.

## Workflow
Small commits with conventional messages (`feat(scope): ...`, `fix`, `test`, `docs`, `chore`). Update
`docs/STATUS.md` and add a decision to `docs/DECISIONS.md` when you choose between real alternatives.
Changing a prompt, guardrail rule or threshold: run `make eval`; the gate compares against
`evals/baselines/offline.json` and refuses regressions. `--update-baseline` is only for deliberate,
reviewed changes and refuses while thresholds fail.

## Style
Ruff (line length 100), mypy strict on `src`, pytest with `asyncio_mode=auto`.
