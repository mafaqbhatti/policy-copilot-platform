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

## D-007 Client disconnect cancels upstream and persists a partial, flagged run
- What: on disconnect the upstream call is cancelled and the run is stored with state `cancelled`, `complete=false` and only the text the client was shown. A completed generation is stored in full.
- Why: the spec asks both to cancel upstream on disconnect and to persist the final message even if the client drops; these conflict, and cancelling while keeping the record is the safest reading. Unchecked (held) text is never stored as if delivered.
- Alternatives: keep generating after disconnect (spends money for nobody); drop the record (loses audit data).

## D-008 In-memory run store until the DB layer (Milestone 2)
- What: `RunStore` is an interface with an in-memory dev adapter; SQL adapters (SQLite, Postgres) come with the db layer. `agent_runs`/`run_steps` for approvals land in Milestone 4.
- Why: tenant-scoped persistence needs the repository layer built in Milestone 2; the interface is fixed now so nothing else changes.
- Alternatives: build the DB layer first (reorders milestones).

## D-009 SSE producer task with a bounded queue
- What: events are produced by a task feeding a bounded queue; the consumer emits heartbeats on idle and cancels and awaits the producer on close. A consumer that stops draining for `client_write_timeout_s` is treated as gone.
- Why: gives heartbeats, backpressure and deterministic cleanup. A first version dropped the end-of-stream marker when the queue was full and hung; fixed and covered by a test.
- Alternatives: pull-based generator only (no heartbeats while the model is silent).

## D-010 Output guard checks the full text on every chunk
- What: the sliding-window guard re-checks emitted + held text on each chunk (O(n^2) in output length) so patterns spanning chunk boundaries are caught.
- Why: correctness first; outputs are bounded by max_tokens. Revisit with a tail-window check if profiling in Milestone 7 shows a cost.
- Alternatives: check only the held window plus a fixed overlap.

## D-011 Sync SQLAlchemy engine wrapped in asyncio.to_thread
- What: repositories expose async methods but run synchronous SQLAlchemy work in a worker thread.
- Why: SQLAlchemy's asyncio extension needs greenlet (not installed) plus a separate async driver; the sync path works identically for SQLite and psycopg and keeps the dependency set small.
- Alternatives: `sqlalchemy[asyncio]` + aiosqlite/asyncpg.

## D-012 Deny-by-default chunk ACL, enforced in the SELECT
- What: a chunk is visible only if tenant matches, the collection is allowed (when a collection list is given) and the chunk lists one of the caller's roles. Documents with no roles are visible to nobody. Roles live in a `chunk_roles` table and are checked with an EXISTS subquery in the same statement. BM25 statistics are computed only over visible chunks.
- Why: the spec forbids post-retrieval filtering; scoring only visible rows also stops restricted content from influencing rankings.
- Alternatives: a roles array column (not portable to SQLite); a role-based view per tenant.

## D-013 Relevance threshold is on cosine similarity
- What: RRF fuses the vector and text rankings, but the "I do not know" threshold applies to the cosine score, which both search methods return.
- Why: RRF scores are rank-based and not comparable across queries; cosine similarity is.
- Alternatives: normalised BM25; a reranker score.

## D-014 ACLs come only from the folder manifest, never from documents
- What: `acl.yaml` in the source folder maps path globs to collection and allowed roles (first match wins). Document front matter can set the title only. A file with no matching rule is skipped and reported; a rule with no roles is rejected.
- Why: a poisoned or careless document must not be able to widen its own visibility; deny by default.
- Alternatives: per-document front matter ACLs (self-granting risk); directory-name conventions (implicit and easy to get wrong).

## D-015 Document hash covers ACL, collection and chunking config
- What: the stored `content_hash` is sha256 over pipeline version, chunk size/overlap, embedding model, collection, roles and text. Unchanged hash means no parse-to-embed work at all.
- Why: ACL or config changes must re-index, while an identical re-run must not call the embedding API.
- Alternatives: text-only hash plus a separate ACL check (still re-embeds or needs a second code path).

## D-016 Quarantine on poisoned documents removes the indexed copy
- What: documents matching injection/exfiltration heuristics (visible or hidden text) are not indexed, any previously indexed version is deleted, and the rule ids are reported. Parse or embedding failures keep the previous version. Skipped (unsupported, oversize, no-ACL) files count as present and are never deleted.
- Why: a document that turns malicious after being benign must stop being served; an unreadable file should not silently erase knowledge.
- Alternatives: keep the old version on quarantine (serves stale content that is now untrusted).
- Known limit: heuristics are high-precision and will miss novel phrasings; the runtime layer (09) still treats retrieved text as untrusted.

## D-017 Eval threshold chosen on the dev split; honest numbers reported
- What: chunk size/overlap (400/60) and `min_score` (0.30) were chosen by sweeping the dev split only; the test split is reported untouched. The app default `retrieval_min_score` stays 0.25 (placeholder) because it must be re-tuned per embedding model.
- Why: tuning on the reported data would inflate results. The fake hash embedder separates answerable from unanswerable questions poorly (cosines overlap in 0.15 to 0.26), so the gate is conservative: refusal correctness 1.0 at the cost of about 30 percent false refusals. Safest reading of "say you do not know instead of guessing".
- Alternatives: gate on cosine OR lexical support (more knobs, hurts true paraphrase retrieval with a real embedder); lower threshold (answers unanswerable questions).

## D-018 "I don't know" is a deterministic canned reply with no model call
- What: below the relevance threshold the API returns a fixed message, provider "none", zero tokens, and (for streaming) a persisted run. The model is never asked to answer from nothing.
- Why: nothing to ground an answer in, nothing to pay for, and no chance of a guess. Non-policy intents (ticket actions) will bypass this gate in the agent loop (Milestone 3/4) via the router's "uses RAG" feature.
- Alternatives: let the model reply with a "no context" prompt (can still hallucinate).

## D-019 Citation validity: flagged now on non-stream, enforced by output guard in Milestone 5
- What: `/v1/chat` returns `invalid_citations` for [n] outside this retrieval. The streaming path returns citations on `done`; validity enforcement for streams moves into the output guard (Milestone 5).
- Why: the spec places citation validity in layer 09 output guardrails.

## D-020 Fake embedder drops stop words and has configurable dimension
- What: `fake_embedding` uses the shared `textutil.tokenize`; `FakeLLMProvider(embed_dim=...)` (default 64; evals use 256).
- Why: more realistic cosine scores for natural-language questions; the pgvector column dimension must match the embedder.

