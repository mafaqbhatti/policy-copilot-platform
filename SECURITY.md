# Security Policy

## Supported Versions

Policy Copilot Platform is maintained on the `main` branch as a reference platform and live portfolio deployment.

| Branch / Release | Supported |
|---|---|
| `main` (latest) | Yes |
| Older commits / tags | No |

## Security Model

The platform is built around defense-in-depth controls documented in [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md):

- **Authentication & authorization:** Production mode (`AIPLATFORM_ENV=prod`) requires OIDC/JWT authentication with asymmetric signatures (`RS256`, `ES256`, etc. — HMAC and `none` are rejected) and refuses development header auth. Tool execution and administrative endpoints are checked by a deny-by-default policy engine.
- **Tenant & role isolation:** `tenant_id` is scoped in every query and reinforced by PostgreSQL Row-Level Security (`FORCE ROW LEVEL SECURITY` under the `aiplatform_app` role). Document ACLs are enforced inside the SQL retrieval query, never post-filtered.
- **Human-in-the-loop approvals:** Destructive tool actions pause for explicit human approval bound to a SHA-256 hash of the exact arguments, with separation of duties (no self-approval) and single-use CAS execution.
- **Guardrails & secrets:** Input, retrieved context, output, and tool-argument checks defend against injection, PII/secret leakage, and URL exfiltration. Secrets are read exclusively from environment variables, masked in `Settings` serialization/repr, and never logged or sent to browser bundles.
- **Supabase Data API lockdown:** Application tables revoke privileges from `anon` and `authenticated` roles so all access flows through the FastAPI backend.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately through GitHub Security Advisories on this repository (Security -> Advisories -> Report a vulnerability) or by contacting the repository maintainer listed in `README.md`.

Please include:
- A clear description of the vulnerability and its potential impact.
- Minimal steps to reproduce (without testing against live third-party user data or abusing demo spend quotas).
- Any suggested remediation if known.

## Handling of Demo Credentials and Live Deployment

- The public demo deployment uses synthetic documents and synthetic tickets only.
- Do not submit real personal data, proprietary documents, or credentials to the demo environment.
- Never commit `.env` files, provider API keys, or Supabase `service_role` keys to version control.
