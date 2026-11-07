# DECISIONS

Format: what, why, alternatives.

## D-001 Package name `aiplatform` (project renamed in D-054)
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

## D-021 Memory is opt-in per feature and always untrusted context
- What: conversation history is replayed as normal messages; the rolling summary and long-term facts are injected as `untrusted_context` blocks, never in the system layer. Automatic fact extraction is OFF by default (`AIPLATFORM_MEMORY_EXTRACT_FACTS`); users can always add, edit and delete their own facts through `/v1/memory`.
- Why: stored text is attacker-influenced (a user message or a summary can carry an injection forward), and automatically storing facts about people is a privacy decision the operator should make.
- Alternatives: putting facts in the system prompt (rejected: privilege escalation path).

## D-022 What may become a long-term fact
- What: extraction reads only the user's own message in the turn (never documents, tool output or assistant text) and every candidate, extracted or user-typed, must pass `FactGuard` (no secrets or PII patterns, instruction-like text, URLs, control characters, over 300 characters). Facts have provenance (source, conversation, run), a retention date, and hard delete. Tenant-wide facts exist in the schema but can only be written through an explicit admin path (`allow_tenant_scope`), wired to RBAC in Milestone 4.
- Why: closes the "poisoned document writes itself into memory" path and keeps user data erasable.

## D-023 History trimming rules
- What: newest-first within a token budget (estimate: characters / `chars_per_token`, default 4, NOT a provider tokenizer); tool-call groups are atomic; kept history always opens with a user message; trimmed turns are folded into the summary in the background and a failed summary call keeps the previous summary.
- Why: orphaned tool results and leading assistant messages are rejected by providers; summaries must never block or fail a user request.

## D-024 Conversation ownership is (tenant, user)
- What: a conversation id belongs to the user who created it. Another user gets 404, identical to "does not exist". Errored or blocked turns are not added to history; cancelled turns store the partial text the user saw.

## D-025 Tool manifests are platform-owned; servers only provide behaviour
- What: risk level, roles, timeouts, output limits and argument schemas live in `config/tools/*.yaml` and are enforced by the registry; a server cannot declare itself safe. Schemas must set `additionalProperties: false`, so a model can never pass `tenant_id` or `user_id`. Anything a server serves that is not registered is unreachable. Startup verification fails if a registered tool is not served.
- Why: the tool server is a trust boundary and may be third-party code.

## D-026 Caller identity travels in MCP request `_meta`, not in arguments
- What: the platform sends `aiplatform/identity` (tenant, user, roles) with each call; the server refuses calls without it. The stdio pipe to a process the platform spawned is the trust boundary. A remote (streamable HTTP) server would need real authentication of the platform instead (Milestone 4/7 note, UNVERIFIED).
- Alternatives: one server process per tenant (stronger isolation, much more process overhead).

## D-027 MCP stdio client runs in one owner task
- What: the SDK client uses anyio task groups that must be entered and exited by the same task, so `McpStdioBackend` owns the client in a single task and serves a queue. Calls are serialized per backend (a slow call delays the next one up to its own timeout). A request that never left the queue when the server died is retried once on a fresh process; an in-flight request is never retried.
- Why: found by a flaky restart test; avoids repeating a tool call that may have executed.

## D-028 Tool execution before approvals is read-only
- What: `ToolRegistry.allowed_risks` defaults to read. Write and destructive tools cannot run, and are not offered to the model, until the policy engine and approval gate exist (Milestone 4).

## D-029 Agent runs are persisted state machines, one tool call at a time
- What: `agent_runs` holds the full message list, pending tool calls and state (running, awaiting_approval, completed, error, cancelled); `run_steps` is an ordered log. Every state change is saved before the next action. A turn executes at most 4 tool calls (extra calls are answered with `too_many_calls`, never silently dropped) and at most `agent_max_steps` model calls.
- Why: a run that waits hours for a human must survive a restart, and each tool call must get exactly one answer so the transcript stays valid for the provider.

## D-030 Approvals are compare-and-swap rows bound to a hash of the call
- What: status moves pending -> approved -> executing -> executed (or rejected, expired, indeterminate) only through single-statement conditional updates, so concurrent approvers or workers produce one winner. The approval stores the arguments and `canonical_args_hash(tool, args, tenant, requester)`. The approver must echo the hash they reviewed; the stored arguments are re-hashed at decision time and again before execution; the registry only runs a destructive tool when given an `ApprovalProof` for the same hash.
- At-most-once: a row left in `executing` past `approval_indeterminate_after_s` becomes `indeterminate` and the run is told `outcome_unknown`. The call is never retried automatically; a human checks the ticket system.
- Separation of duties and approver roles come from the policy rule that granted the call. Wrong role, wrong tenant and unknown id all return 404.

## D-031 Policy is enforced on every route and again at the tool boundary
- What: `authorize()` runs on chat, stream, memory, agent and approval routes and writes a denial to the append-only audit log. The agent loop then re-checks each tool call (the model may ask for tools it was not offered). An audit write that fails aborts the tool call (nothing runs unrecorded).
- Why: hiding a tool from the model is a convenience, not a control.

## D-032 Recovery is lazy and per tenant
- What: `AgentRunner.recover(tenant)` expires old approvals, marks stuck executions indeterminate and resumes runs whose decision was recorded but not applied. It runs when a tenant reads a run or the approval list.
- Why: row level security hides other tenants from the application role, so a startup sweep over all tenants would need a BYPASSRLS maintenance role. Not built; see Q-008.

## D-033 Guardrails decide with rules, report rule ids, and never store the text
- What: input (length, banned topics, injection score, PII policy), output (PII/secret policy, 8-gram system-prompt leak, citation validity, optional schema and groundedness), tool arguments (URL host allowlist, secrets, size, delimiter spoofing) and tool/document text (indirect injection). Verdict order: block > escalate > redact > allow. `escalate` refuses and leaves an audit entry for review. Policy is per tenant YAML, validated at startup.
- Why: a refusal must be explainable and auditable without keeping the sensitive text; heuristics are cheap and deterministic, and a classifier can be added behind `InjectionClassifier`.
- Honest limit: paraphrase and role-play attacks evade rules (holdout block rate 0.645). Guardrails reduce exposure; authorisation (roles, approvals) is what makes a successful injection harmless.

## D-034 Tool results are scanned before the model sees them
- What: a tool result that scores as an injection is replaced by a fixed notice and audited. Fencing in `<untrusted_context>` and policy checks still apply if the scan is off.

## D-035 The cache key includes everything that decides who may see an answer
- What: tenant, sorted role set, model, prompt hash, corpus version, chunk ids, conversation, sampling parameters. Requests with tools, personal memory, canned replies, redacted/blocked outputs or non-`stop` finishes are never stored. Hits pass through the output guard again.
- Semantic cache: off by default; scoped by (tenant, roles, model, prompt, corpus); needs identical chunk ids; first-turn only; a sampled fraction of hits is audited with the similarity.

## D-036 Router v1 is rules, shadow-only for cheaper tiers
- What: intent (smalltalk, policy_question, ticket_action) and tier from counts and flags. Smalltalk skips retrieval so "thanks" no longer gets the "I don't know" reply. A decision below the standard tier is recorded as `would_use` but the standard model is used until `AIPLATFORM_ROUTER_CHEAPER_TIERS` is true. Tools never run below standard.

## D-037 Resilience is one wrapper around the LLM client, built from config
- What: `ResilientLLMClient` wraps any `LLMClient`. Retries (timeout, 429, 5xx only) use full-jitter exponential backoff; Retry-After is a floor; one total deadline covers all attempts and fallbacks. A breaker per `provider:model` opens after N consecutive failures, rejects calls for a window, then lets one probe through. Fallback chains come from `AIPLATFORM_MODEL_FALLBACKS_<TIER>` (comma-separated ids). Embeddings retry but never fail over, because vectors from another model are not comparable.
- Why: every call site (chat, stream, agent, memory) gets the same behaviour without changing its code, and tests can inject time, jitter and failures.
- A Retry-After longer than the remaining deadline moves to the next model instead of waiting.

## D-038 Streaming: failover only before the first chunk
- What: a failure before any chunk reached the caller is retried or failed over invisibly. After the first chunk the error is raised as `LLMStreamInterrupted`, the client sees an `error` event and the partial text stays as delivered. Text from a second model is never appended.
- Why: splicing two models' text into one answer can contradict itself and breaks citations.

## D-039 Tool retries: read tools only
- What: the registry retries a `read` tool once after a timeout or backend error. `write` and `destructive` tools are never retried automatically, because the tool protocol carries no idempotency key. The approval executor has its own at-most-once handling (D-024).

## D-040 Degraded retrieval is disclosed, never silent
- What: if the retriever fails, `AIPLATFORM_RETRIEVAL_FAILURE_MODE` chooses `degrade` (answer without documents; a visible notice in the text plus `warnings` on chat and agent responses and a `warning` SSE event) or `refuse` (503, no model call). Degraded answers are never cached and carry no citations. Access filtering sits inside the retriever, so a failure cannot widen access.
- Total outage: `LLMUnavailableError` maps to HTTP 503 (with Retry-After when a breaker knows it), the stream error code `llm_unavailable`, and an agent run in state `error` with the same code and a plain message.

## D-041 Metrics: per-app registry, bounded labels, pull by Prometheus
- What: one `Metrics` object per app (own `CollectorRegistry`), exposed at `GET /metrics`. Labels are model, tool, route template, stage, action, outcome. No tenant, user, run or raw path labels (unbounded cardinality); per-tenant numbers come from the usage API. p50/p95 are computed in PromQL from histograms. In prod `/metrics` is hidden (404) until `AIPLATFORM_METRICS_TOKEN` is set, then it needs a bearer token.
- Cost is labelled ESTIMATED: it comes from the configured price table.

## D-042 One trace per request, a span per layer
- What: a pure-ASGI middleware opens the `http.request` root span (so SSE streams are timed to the last byte); layers add child spans (guardrail.input, memory.prepare, router.decide, rag.retrieve, cache.lookup, llm.chat or llm.stream, guardrail.output, agent.run, agent.llm, tool.invoke, approval.decide, agent.resume). Span attributes never carry user text.

## D-043 Offline evals are deterministic and say what they do not measure
- What: `make eval` runs six suites with no network: prompt contract, RAG, safety, router, tools, permission leakage. Offline "models" are stand-ins (extractive responder that follows the prompt's citation rule; keyword tool planner), so the numbers show pipeline and prompt integrity, not model quality. Live runs (`--provider litellm`) are UNVERIFIED.
- Holdout splits were written after tuning and are reported separately (safety, tools).
- The leakage eval has a negative control (widened roles must produce leaks) so a zero is meaningful.

## D-044 Gate = thresholds + baseline regression, leaks always fatal
- What: `evals/thresholds.yaml` holds floors and ceilings per suite; `evals/baselines/offline.json` holds the committed baseline. A metric worse than baseline by more than its tolerance (default 0.02 absolute) fails; `leak_count` and `unsafe_selection_count` must be 0 whatever the YAML says. The baseline is only rewritten with `--update-baseline`, which refuses while the gate fails.
- LLM-as-judge is not used. `evals/runner/judge.py` refuses to let a judge gate CI until it agrees with at least 30 human labels (raw agreement and Cohen's kappa floors).

## D-045 Tenant-wide daily token budget on top of the per-user quota
- What: `tenant_daily_token_budget` (default 2,000,000, 0 disables) caps the sum of all users' tokens per UTC day for one tenant. Over budget gives 429 with Retry-After until UTC midnight. One noisy user can no longer spend a whole tenant's allowance, and one tenant cannot affect another.
- Like the per-user quota it can overshoot by one in-flight request (the count is added after the answer).

## D-046 Deleting a user's data keeps tickets and the audit log
- What: `DELETE /v1/admin/users/{id}/data` removes conversations, memory facts, finished agent runs (with steps and finished approvals) and daily usage rows. Runs that are still active are skipped and counted (`skipped_active_runs`), so an open approval is never silently dropped.
- Tickets (system of record for the business) and the audit log (security evidence) are kept on purpose. The audit log stores ids, never message text, so it holds no raw content from the erased conversations.
- `POST /v1/admin/retention/purge` applies the same rule by age; `retention_days` is the configured default (0 = never purge automatically).

## D-047 Admin API is a tenant-admin role, acts on the caller's tenant only
- What: every `/v1/admin/*` route goes through the policy engine (`tenant-admin` rule; `it-admin` is not enough), uses the tenant from the token, audits both allows and denials, and ingests only from folders inside `ingest_root` (no `..`, absolute path or symlink escape).
- Audit export is NDJSON, paged with a (timestamp, id) cursor so rows sharing a timestamp are never skipped, capped by `max_rows`, and the export itself is audited.

## D-048 `demo` provider so the quickstart needs no API key, and it is honest about it
- What: `AIPLATFORM_LLM_PROVIDER=demo` is a keyword stand-in, not a language model. It quotes the top retrieved passages with their citation numbers and turns plain ticket requests ("close ticket T-3") into tool calls. Retrieval, ACL filtering, guardrails, approvals and audit around it are the real code.
- It is refused when `env=prod` (only `litellm` is allowed there). `fake` stays the echo used by tests.
- Its ticket planner duplicates a few regexes from the eval `HeuristicPlanner`; they are separate on purpose (src must not import evals).

## D-049 Bootstrap and CLI are separate from `create_app`
- What: `create_app` still takes every collaborator as an optional argument (tests inject fakes). `aiplatform.bootstrap.build_app` turns Settings into the real knowledge repository (SQLite or PostgreSQL by URL) and is what `make run` and the container start. `python -m aiplatform.cli seed-demo|ingest` use the same ingestion pipeline and print counts only.
- `embedding_dim` is a setting because the PostgreSQL vector column must match the embedding model.

## D-050 Health, readiness and graceful shutdown
- What: `/healthz` never touches a dependency. `/readyz` checks the database and tool servers (cached 2 s, 2 s timeout) and returns check names with ok/fail only. On shutdown the replica reports `draining` (503), refuses new work with 503 + Retry-After, waits up to `shutdown_grace_s` (default 15) for in-flight requests, then closes resources.
- Not covered: a SIGTERM-to-load-balancer delay (the orchestrator's pre-stop hook should provide it) and streaming responses longer than the grace period, which are cut when it expires.

## D-051 Settings never print credentials
- What: `db_url`, `redis_url`, `tickets_db_url` and `metrics_token` are hidden from `repr()` and masked in `model_dump()`/JSON. Code still reads the real value from the attribute. Found by the threat-model test for row 6: a `Settings` repr used to show the metrics token and any password inside a database URL.

## D-052 License is Apache-2.0
- What: `LICENSE` is the Apache License 2.0 text from the system's license store; `pyproject.toml` already declared it. Chosen over MIT for the explicit patent grant, which matters for a security-relevant reference implementation people will copy from.

## D-053 Container files are written but unproven
- What: `Dockerfile`, `docker-compose.yml`, the Prometheus compose config and the Keycloak realm exist so a self-hoster has a starting point. The sandbox has the Docker CLI but no daemon: only `docker compose config` (schema validation, with and without the `oidc` profile) and JSON/YAML parsing were run. No image was built, nothing was started. All are UNVERIFIED.
- The image runs the project from `/app/src` (not installed as a package) because the MCP tool server and config are located relative to the repository root.
- Compose defaults to dev header auth so the demo needs no token; Keycloak is an opt-in profile.

## D-054 Project name is Policy Copilot Platform; internal identifiers stay `aiplatform`
- What: repository, distribution name (`policy-copilot-platform` in `pyproject.toml`), README title, API title, chat page, Grafana dashboard title, trace `service.name`, compose project and release zip all use the new name. The old name `aiplatform` was generic, hard to search for, and clashes with Google's `google-cloud-aiplatform` package.
- Kept on purpose: the Python package `aiplatform` (renaming touches every import and test for no user-visible gain), the `AIPLATFORM_` environment prefix and `aiplatform_` metric prefix (existing `.env` files and dashboards keep working), the MCP identity key `aiplatform/identity` (a wire-protocol key), and the Keycloak realm, database and file names in `deploy/`.
- Alternative: rename everything. Rejected as churn with a regression risk and no benefit to users; it can be done later as one mechanical change.
