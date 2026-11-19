# Design Specification — Policy Copilot Platform (`web/`)

## 1. Skills Used

Two web/design skills were installed in this environment and read in full prior to designing:
1. **`hallmark` (v2.0.0)** — `C:\Users\user\.gemini\config\skills\hallmark\SKILL.md`. Applied its hard floor: CSS token discipline at `:root`, no literal colors outside the token block, no `transition: all`, `overflow-x: clip` on `html` and `body`, `minmax(0, 1fr)` grid tracks, instant `:focus-visible`, `prefers-reduced-motion: reduce`, no invented numbers, no all-caps tracked eyebrows, no middle-dot meta strings, no arrows glued to link text, no emoji icons, no card-in-card nesting, no purple/blue gradients, and capped centered container at wide viewports.
2. **`modern-web-guidance`** — `C:\Users\user\.gemini\config\plugins\modern-web-guidance-plugin\skills\modern-web-guidance\SKILL.md`. Applied modern semantic HTML/CSS/DOM guidance (accessible landmark regions, native `<dialog>` / drawer semantics, keyboard focus management, responsive CSS Grid without horizontal overflow).

## 2. Subject Vocabulary & Principles

Policy Copilot Platform is not a consumer chatbot or a SaaS landing page. Its visual vocabulary comes from **internal compliance ledgers, policy binders, and access-control audit sheets**:
- **Controls first, chat second:** The app opens directly into the working Assistant workspace with zero marketing hero. Every screen surfaces verifiable evidence — citations, SHA-256 argument hashes, policy decisions, sample sizes, and audit entries.
- **One signature visual element, quiet everywhere else:** When a policy document is withheld by role-based access control, the interface renders a tactile **Redaction Bar** — a high-contrast solid ink bar (`#111827`) stamped with the exact policy reason (e.g., `Redacted — restricted document, requires exec role`) instead of an empty state or vague error.
- **Structural borders over soft-shadow cards:** Surfaces are separated by crisp 1 px rules and deliberate spacing rather than floating drop-shadow boxes.
- **Zero fabricated numbers:** When `/v1/public/stats` returns `n = 0` or `/v1/public/evals` has no live run yet, the UI renders an explicit empty state explaining what command populates it.

## 3. Color System (6 Named Hex Colors)

All colors are declared once in `web/src/styles/tokens.css`. Contrast ratios are verified automatically by `node web/scripts/check-contrast.mjs` against WCAG 2.1 AA (>= 4.5:1 normal text, >= 3.0:1 UI components).

| Token | Name | Hex | Role | Verified Contrast |
|---|---|---|---|---|
| `--color-ground` | Archival Ground | `#F4F5F7` | Outer workspace background | Base ground |
| `--color-surface` | Ledger Surface | `#FFFFFF` | Primary reading surface, tables, drawers | Base surface |
| `--color-ink` | Ink Slate | `#111827` | Primary text, headings, Redaction Bar fill | 17.7:1 on Surface, 16.1:1 on Ground |
| `--color-muted` | Secondary Slate | `#475569` | Secondary descriptions, captions, table headers | 7.58:1 on Surface, 6.91:1 on Ground |
| `--color-signal` | Policy Cobalt | `#1D4ED8` | Primary actions, active route, citation links, focus ring | 6.70:1 on Surface (and White on Cobalt) |
| `--color-crimson` | Audit Crimson | `#991B1B` | Refusals, guardrail blocks, denied decisions, errors | 8.70:1 on Surface, 7.93:1 on Ground |

Structural rules and subtle surface tints are derived solely via `color-mix()` from these six tokens (`--color-rule: color-mix(in srgb, var(--color-ink) 14%, var(--color-surface))`), so no extra literal hex values appear anywhere past the token block.

## 4. Typography Roles (2 Families)

- **UI & Prose (`--font-sans`):** `'IBM Plex Sans', 'Segoe UI', system-ui, -apple-system, sans-serif`
- **Technical Identifiers (`--font-mono`):** `'IBM Plex Mono', ui-monospace, SFMono-Regular, Consolas, monospace` — restricted strictly to SHA-256 argument hashes, run IDs, trace IDs, rule IDs, and JSON audit entries. Never used for ordinary UI labels, buttons, or table headers.

| Role | Size | Weight | Tracking / Case | Usage |
|---|---|---|---|---|
| Screen title | `1.5rem` (24 px) | 600 | `-0.02em`, sentence case | Top of each workspace screen |
| Section heading | `1.0625rem` (17 px) | 600 | `-0.01em`, sentence case | Panel and table headings |
| Body & answers | `0.9375rem` (15 px) | 400 | normal, line-height 1.6 | Streamed answers, policy quotes |
| UI label / nav / table head | `0.875rem` (14 px) | 500 | normal, sentence case | Navigation, form labels, column heads |
| Identifier / code | `0.8125rem` (13 px) | 400 | normal, `--font-mono` | `args_hash`, `run_id`, `rule_id`, SQL/JSON |

## 5. Layout Concept & ASCII Wireframes

### Desktop (1280 px, container capped at `1240px` centered)

```text
+----------------------------------------------------------------------------------+
| Policy Copilot Platform   Assistant  Approvals  Trust Console  Metrics  Arch     |
|                                               [Persona: Alice (Employee) v] [OK] |
+----------------------------------------------------------------------------------+
| Notice: Synthetic demo data only. Do not submit personal or company information. |
+----------------------------------------------------------------------------------+
|                                                      |                           |
|  Policy Assistant                                    |  Evidence & Access Drawer |
|  Ask HR/IT policy questions with verified citations. |                           |
|                                                      |  [1] travel-policy.md     |
|  Quick prompts: [Meal cap] [Exec comp] [VPN policy]  |  "Daily meal allowance..."|
|                                                      |                           |
|  --------------------------------------------------  |  Access control status:   |
|  You: What is the executive bonus policy?            |  +---------------------+  |
|                                                      |  | REDACTED            |  |
|  Assistant:                                          |  | Restricted document |  |
|  I don't have enough information in the documents    |  | Requires exec role  |  |
|  available to your role to answer that question.     |  +---------------------+  |
|  +------------------------------------------------+  |                           |
|  | REDACTED  Restricted — requires the exec role  |  |  Metadata                 |
|  +------------------------------------------------+  |  Run: 4f9a...  Model: ... |
|  --------------------------------------------------  |                           |
|  [ Ask a policy question...               ] [Send]   |                           |
+----------------------------------------------------------------------------------+
```

### Mobile (360 px — single column, zero horizontal overflow)

```text
+----------------------------------+
| Policy Copilot Platform          |
| [Persona: Alice (Employee) v]    |
| Assistant | Approvals | Trust    |
| Metrics   | Architecture         |
+----------------------------------+
| Synthetic demo data only.        |
+----------------------------------+
| Policy Assistant                 |
| [Meal cap] [Exec comp]           |
| -------------------------------- |
| You: What is the daily meal cap? |
| Assistant: Daily meals are ...[1]|
| [View source passage 1]          |
| -------------------------------- |
| [ Ask a policy question...     ] |
| [ Send ]         [ Stop ]        |
+----------------------------------+
```

### Other Screens Summary
- **Approvals & Runs (`/approvals`):** Left column runs ticket actions (e.g., close ticket T-3) and displays step timeline (`llm` / `tool` / `approval`) with exact `args_hash`; right column lists pending approvals with Approve / Reject controls and a dedicated button showing the platform's refused self-approval check.
- **Trust Console (`/trust`):** Top section is a one-click Red-Team Runner (Prompt Injection, Cross-Role Exec Request, Self-Approval Attempt, Oversize Input) displaying decision, rule ID, and linked audit log entries. Bottom section is the 3-Persona Role-Diff comparison asking one question as Employee, IT Agent, and Executive side by side, displaying the Redaction Bar on restricted columns.
- **Live Metrics & Evals (`/metrics`):** Provenance bar (window toggle `24h` / `7d`, separate Visitor vs Probe sections so probe traffic is never mixed with visitors), clean tabular metrics with explicit `n=0` empty state, plus Committed Evals & Negative-Control Proofs (broken ACL leak count + broken prompt gate failure).
- **Architecture (`/architecture`):** All 12 layers rendered from `web/src/data/layers.ts` in a structured ledger table linking each layer to its source path, test suite, and `docs/VERIFICATION.md` row.

## 6. Anti-Tells Review & Revisions

Reviewed the initial draft against every generated-UI tell:

1. **Cream background + high-contrast serif + terracotta accent:** Avoided completely. Selected cool archival paper (`#F4F5F7`) with clean sans-serif (`IBM Plex Sans`) and cobalt (`#1D4ED8`) + crimson (`#991B1B`).
2. **Near-black background with acid-green/vermilion accent:** Avoided. Designed a bright daylight ledger surface rather than a dark cyber-console.
3. **Broadsheet hairline rules and zero radius:** Revised initial `0px` corners to a deliberate `4px` structural radius on controls and containers so the UI reads as a modern internal tool rather than a newspaper parody.
4. **Identical rounded cards with soft shadows and gradient washes:** Removed all `box-shadow` card grids and background gradients; replaced them with asymmetric split workspaces and clean 1 px structural dividers.
5. **All-caps eyebrow labels, middle-dot meta strings, arrows glued to links, monospace for small labels:** Stripped all uppercase eyebrows (`text-transform: uppercase` banned), replaced middle-dot metadata strings with structured key-value cells, removed arrows from links, and restricted `--font-mono` strictly to hashes/IDs/JSON.
6. **Centered hero with big number, emoji icons, fade-and-slide sections, accented single word in heading:** Removed any marketing hero (app opens straight into the Assistant), banned emoji icons (using clean inline SVG geometric icons or plain text), removed scroll reveal animations, and kept every heading uniform weight and color.
