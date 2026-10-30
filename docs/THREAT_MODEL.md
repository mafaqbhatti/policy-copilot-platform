# THREAT MODEL

Each threat lists the mitigation, the layer that owns it, and the test that proves it.
Status: PLANNED until the test exists and passes (updated per milestone).

| # | Threat | Mitigation (layer) | Test | Status |
|---|---|---|---|---|
| 1 | Direct and indirect prompt injection (user text, documents, memory, tool output) | Layered prompt, untrusted delimiters, hardening block (02); injection heuristics (09) | tests/unit/test_prompts.py (user text vs system layer); tests/security (M5, M7) | PARTIAL: system-layer isolation tested; end-to-end in M5/M7 |
| 2 | Data exfiltration through tool arguments or URLs | Tool-argument guardrails with host allowlist before approval gate (09) | tests/security (M5, M7) | PLANNED |
| 3 | Cross-tenant or cross-role leakage via RAG or cache | ACL inside the SQL query (03); cache key includes tenant and role-set hash (10); tenant_id on every table + RLS | tests/security/test_rag_acl.py (SQLite + Postgres, 14 crafted queries x 4 role sets); tests/contract/test_memory_stores.py; tests/tools (M5, M7 add cache) | PARTIAL: RAG, memory and ticket isolation tested; cache in M5 |
| 4 | Privilege escalation through tool arguments | Deny-by-default PolicyEngine at tool execution, schema validation (06, 07) | tests/security (M4, M7) | PLANNED |
| 5 | Approval bypass or tampering | Approval bound to hash of exact arguments, approver permission, expiry (08) | tests/integration (M4), tests/security (M7) | PLANNED |
| 6 | Token and secret leakage in logs or prompts | Log redaction, output guardrails, secrets only from env (09, 12) | tests/security (M1, M7) | PLANNED |
| 7 | Denial of wallet (cost abuse) | Per-user rate limits, token quotas, budget caps (07, 12) | tests/security (M4, M7) | PLANNED |
| 8 | Poisoned documents at ingestion | Ingestion scanning, delimiters, provenance, hash (03, 09) | tests/unit/test_ingest_parts.py, tests/integration/test_ingest_pipeline.py (hidden HTML, zero-width text quarantined) | PARTIAL: ingestion scan tested; end-to-end in M7 |
| 9 | Memory poisoning (an injection or document persisted as a "fact" or summary and replayed later) | Extraction reads user text only; FactGuard on every fact; facts and summaries injected as untrusted context, never system; delimiter look-alikes neutralized (05, 02) | tests/unit/test_memory_extract.py, tests/integration/test_memory_api.py | TESTED (guard is regex based: a paraphrased injection can still be stored; it stays fenced as untrusted data) |
| 10 | Reading another user's conversation or memory | Ownership on (tenant, user) in every query; 404 identical to not found; RLS on Postgres (05) | tests/contract/test_memory_stores.py, tests/integration/test_memory_api.py | TESTED on SQLite and Postgres |
| 11 | Model calls a tool that was never registered, or smuggles arguments (tenant_id, user_id) | Platform-owned manifests, unknown-tool rejection, strict schemas with additionalProperties false, identity from the authenticated request only (06) | tests/tools/test_registry.py, tests/tools/test_mcp_stdio.py | TESTED |
| 12 | Poisoned tool output (for example a ticket description containing instructions) | Tool output treated as untrusted data, wrapped in delimiters with look-alikes neutralized, size limited (06, 02) | tests/tools/test_registry.py, tests/tools/test_mcp_stdio.py | TESTED (behavioural resistance of a real model is not measured offline) |
| 13 | Tool server crash, hang or error text leaking internals | Timeouts, typed errors without server text, restart of the stdio process (06) | tests/tools/test_registry.py, tests/tools/test_mcp_stdio.py | TESTED |

Known gap in Milestone 0: authentication is a dev-only header authenticator, refused when env=prod (see DECISIONS.md D-004).
