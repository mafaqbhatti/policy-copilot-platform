# Lessons Learned (Real Problems Met During This Build)

Every entry below documents an actual defect, environment constraint, or surprise encountered while taking Policy Copilot Platform from a local reference repo to a live-deployment architecture.

## 1. Windows `ProactorEventLoop` 15.625 ms Timer Resolution Broke an Existing Async Test
Running the baseline `pytest` suite on Windows produced `605 passed, 1 failed`: `test_sse_consumer_task_cancellation_cancels_upstream` finished all 200 chunks in 24 ms despite `delay_s=0.01` per chunk.
- **Root cause:** On Windows, `asyncio.ProactorEventLoop._clock_resolution` is `0.015625` s (15.625 ms). Because `0.01 < 0.015625` and the SSE producer/consumer queue kept the loop busy, every `asyncio.sleep(0.01)` satisfied `handle._when < now + _clock_resolution` and fired immediately without waiting.
- **Fix:** Raised the test's per-chunk delay to `0.02` s (`tests/unit/test_streaming.py`), exceeding Windows clock resolution so cancellation happens mid-stream reliably on both Linux and Windows.

## 2. Custom Exceptions Inside ASGI `receive()` Got Turned Into HTTP 400 by FastAPI
In `RequestSizeLimitMiddleware`, raising a custom `_BodyTooLargeError` inside the wrapped `receive()` when a chunked body exceeded `max_request_body_bytes` caused FastAPI's body reader to catch it and return HTTP `400 Bad Request` instead of `413 Payload Too Large`.
- **Fix:** Track a `too_large` flag inside the middleware and intercept `send()` so that whenever `too_large` is set before response headers leave, the middleware replaces the downstream 400 with a clean JSON `413` response (`src/aiplatform/api/security_mw.py`).

## 3. Unanchored `.gitignore` Rules Silently Dropped Tracked Frontend and Live Eval Files
Two subtle `.gitignore` bugs surfaced during commits:
- `data/` (unanchored) silently ignored `web/src/data/layers.ts`, which would have broken Vercel and CI builds on clean clones. Fixed by anchoring `/data/`.
- `evals/reports/` ignored the directory itself, preventing `!evals/reports/live/*.json` from re-including committed live eval reports. Fixed by switching to `evals/reports/*` followed by explicit negations for `evals/reports/live/`.

## 4. Circular Import Risk When Sharing Demo Reset Logic Between CLI and Admin API
Initially placing `reset_demo_state()` inside `aiplatform.cli` and importing it from `aiplatform.api.admin_routes` would have created a cycle (`admin_routes -> cli -> bootstrap -> app -> admin_routes`).
- **Fix:** Extracted `DEMO_TENANT`, `DEMO_TICKETS`, and `reset_demo_state()` into a zero-FastAPI module `src/aiplatform/db/demo_data.py` shared cleanly by both `cli.py` and `admin_routes.py`.

## 5. `TestClient` Context Exit Triggers Graceful Drain (503) on the Same App Instance
In `test_public_stats_and_evals.py`, querying the same `FastAPI` instance after exiting `with TestClient(app):` returned HTTP `503` because lifespan shutdown had flipped `lifecycle.draining = True`.
- **Lesson:** Testing persistence across restarts should always construct a fresh `create_app()` instance against the same database URL, which simultaneously verifies graceful metric flushing on shutdown and cold-restart reads.

## 6. Smoke-Testing Against the Real Sample Corpus Caught a Weak ACL Probe
The initial `smoke_live.py` executive-ACL check asked a generic *"executive severance and board bonus policy"* question and asserted `len(citations) == 0` for an employee. Against the real sample corpus at a low `retrieval_min_score`, generic terms like *"policy"* matched non-restricted HR documents.
- **Fix:** Anchored both `scripts/smoke_live.py` and the frontend Role-Diff default question to the real executive-only corpus document (`evals/corpus/exec/reorg-plan.md`, *"Project Lighthouse"*), asserting both that zero `exec/` sources or confidential facts leak to an employee AND that the `exec` persona retrieves the `exec/` document.

## 7. Windows Application Control Blocked Unsigned Native Extensions Locally
On this Windows workstation, Windows Application Control blocked loading freshly downloaded native extensions (`mypy`'s mypyc `.pyd` DLL and `@rollup/rollup-win32-x64-msvc.node` required by Vite/Vitest), and Docker Desktop's daemon was not running.
- **Lesson:** Never bypass OS security controls and never claim a blocked check ran. We verified every pure-Python and pure-JS/TS check locally (`ruff`, `pytest`, offline eval gate, `tsc --noEmit`, `eslint`, WCAG AA contrast script, Node 24 direct TS execution of SSE/redaction/persona logic), recorded the local limits transparently in `docs/OPEN_QUESTIONS.md` (Q-020) and `docs/VERIFICATION.md`, and wired the remaining native/container checks into `.github/workflows/ci.yml` (`ubuntu-latest`) and `docs/LIVE_VERIFICATION.md`.
