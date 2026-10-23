# THREAT MODEL

Each threat lists the mitigation, the layer that owns it, and the test that proves it.
Status: PLANNED until the test exists and passes (updated per milestone).

| # | Threat | Mitigation (layer) | Test | Status |
|---|---|---|---|---|
| 1 | Direct and indirect prompt injection (user text, documents, memory, tool output) | Layered prompt, untrusted delimiters, hardening block (02); injection heuristics (09) | tests/unit/test_prompts.py (user text vs system layer); tests/security (M5, M7) | PARTIAL: system-layer isolation tested; end-to-end in M5/M7 |
| 2 | Data exfiltration through tool arguments or URLs | Tool-argument guardrails with host allowlist before approval gate (09) | tests/security (M5, M7) | PLANNED |
| 3 | Cross-tenant or cross-role leakage via RAG or cache | ACL inside the SQL query (03); cache key includes tenant and role-set hash (10); tenant_id on every table + RLS | tests/security (M2, M5, M7) | PLANNED |
| 4 | Privilege escalation through tool arguments | Deny-by-default PolicyEngine at tool execution, schema validation (06, 07) | tests/security (M4, M7) | PLANNED |
| 5 | Approval bypass or tampering | Approval bound to hash of exact arguments, approver permission, expiry (08) | tests/integration (M4), tests/security (M7) | PLANNED |
| 6 | Token and secret leakage in logs or prompts | Log redaction, output guardrails, secrets only from env (09, 12) | tests/security (M1, M7) | PLANNED |
| 7 | Denial of wallet (cost abuse) | Per-user rate limits, token quotas, budget caps (07, 12) | tests/security (M4, M7) | PLANNED |
| 8 | Poisoned documents at ingestion | Ingestion scanning, delimiters, provenance, hash (03, 09) | tests/security (M2, M7) | PLANNED |

Known gap in Milestone 0: authentication is a dev-only header authenticator, refused when env=prod (see DECISIONS.md D-004).
