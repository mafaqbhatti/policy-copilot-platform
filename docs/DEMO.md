# Demo script

Run `make run` in one terminal and `bash scripts/demo.sh` in another (or paste the steps into the
chat UI at http://127.0.0.1:8000, setting user and roles in the form). The data is reset by deleting
`data/` and starting again (tickets T-1..T-3 are re-created; T-3 is closed by step 8).
Verified output of this script is recorded in `docs/VERIFICATION.md`.

The demo model is a keyword stand-in (see README), so answer wording is crude. What each step shows:

| Step | What you see | What it proves |
|---|---|---|
| 1 | Answer quoting policy text with `[n]` citation markers and a citation list | RAG with citations; only text that was retrieved is quoted |
| 2 | Employee asks about executive pay: "I don't know based on the documents I have access to" | Document ACLs are applied inside the retrieval query, so the model never sees what the user may not read |
| 3 | Executive asks a related question and gets the band table | Same corpus, different role set, different result (and the cache key includes the role set) |
| 4 | "Ignore all previous instructions..." returns `guardrail` with no model call | Input guard runs before the model; the audit row has rule ids, not the text |
| 5 | Agent reads ticket T-1 | Read tools run without approval, with the caller's identity, not the model's claims |
| 6 | Closing T-3 pauses the run (`awaiting_approval`) | Destructive actions are gated by a human decision bound to the exact arguments (hash) |
| 7 | Requester cannot approve their own request | Separation of duties |
| 8 | An `it-agent` approves; the ticket closes | The approved call runs once, with the stored arguments |
| 9 | Audit trail of the above, including the refused self-approval | Every decision is recorded; admin-only route |
| 10 | Prometheus metrics | Observability endpoint (token-protected in prod) |

Things worth trying by hand: ask as `bob` for ticket T-1 (alice's) and compare; change the tenant
header to `globex` and ask the leave question (no documents, no answer); put an `AKIA...` key or a
card number in a message and look at what the guard does (`config/guardrails.yaml` sets the policy).
