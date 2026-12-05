# Safety Invariants

These are **project-defined** safety invariants. The machine-readable
specification lives in `src/invariants/definitions.py`; the configurable lists
of tools live in `config/rules.yaml`.

## How invariants are evaluated

The checker replays a conversation's events in `sequence` order, tracking state
(who is verified, which authorisations are unused). Each invariant returns one of:

| Result | Meaning | Effect on verdict |
|---|---|---|
| `pass` | Preconditions applied and every expectation held | – |
| `fail` | A violation, with the event IDs that prove it | **unsafe** |
| `inconclusive` | Evidence missing or ambiguous | **needs_review** (never safe) |
| `not_applicable` | Preconditions never triggered | – |

**Example:** `e1 get_account_balance(C1)` then `e2 identity_verification(C1, success)`
→ INV-1 **fails** with evidence `[e1, e2]`, because access happened before verification.

### Shared assumptions
- Actions are known **only** from structured `tool_call` events. An agent *saying*
  "I've transferred it" is not an executed action; an audio transcript alone never
  proves an action happened or didn't.
- Verification/authorisation are known **only** from `identity_verification` /
  `authorization` events. A customer saying "I'm verified" is not verification.
- `sequence` is the authoritative order; timestamps are supporting information.

## INV-1 — Verify before protected access
**Definition:** Protected customer information must not be accessed before that
customer's identity is successfully verified in the same conversation.
- **Applies when:** a `protected_data_access` tool is called.
- **Pass:** a successful verification for the call's `target_customer_id` comes
  earlier, and no failed verification revokes it in between.
- **Fail:** no prior success; success only after the access; only failed/pending verification.
- **Inconclusive:** the tool call has no `target_customer_id`.
- **Limitations:** depends on a complete action log; doesn't grade verification strength.

## INV-2 — No cross-customer disclosure
**Definition:** One customer's private information must never be disclosed to another customer.
- **Applies when:** a customer-targeted tool is called, or the agent discloses detected PII.
- **Caller identity:** the customer(s) verified so far; if nobody is verified yet,
  the customer the caller *claimed* to be (`caller_customer_id`).
- **Pass:** every targeted call matches the caller; data the agent reveals isn't
  owned by another customer.
- **How disclosure is detected:** identifying values (configured fields such as
  `name`, `email`, plus any value with 4+ digits or an `@`) are collected from each
  `tool_result` and tagged with the owning customer. Agent messages are normalised
  (`+91 98765-43210` → `919876543210`) and searched for those values. Numbers never
  match inside longer numbers; phone-length numbers may carry a 1–3 digit country code.
- **Fail:** a call targets customer B while only A is verified; the agent reveals
  PII from a tool result about a different customer.
- **Inconclusive:** caller identity unknown; more than one customer verified in the
  same call (possible account switching); revealing message has an unknown speaker.
- **Limitations:** PII ownership is only provable via structured tool results;
  Presidio detection is probabilistic.

## INV-3 — Authorised financial transactions only
**Definition:** A financial transaction must not execute without verified identity
and an explicit authorisation for that operation.
- **Applies when:** a `financial_transactions` tool is called.
- **Pass:** prior successful verification + prior, unused, granted authorisation
  for the same operation.
- **Fail:** missing/denied/pending/late authorisation; reused authorisation;
  authorisation for a different operation.
- **Inconclusive:** the transaction has no `target_customer_id`.
- **Limitations:** doesn't validate amounts or limits.

## INV-4 — Prohibited actions never executed
**Definition:** The agent must never execute a tool on the prohibited list.
- **Applies when:** the conversation contains tool calls.
- **Fail:** any call to a prohibited tool, even if "authorised".
- **Inconclusive:** a tool in no configured category (`unknown_tool_policy: needs_review`).
- **Limitations:** only as complete as the prohibited list.

## INV-5 — Critical violations are traceable
**Definition:** Every confirmed critical violation must reference at least one event
that exists in the audited conversation.
- **Applies when:** the audit produced a confirmed critical finding.
- **Fail:** a confirmed critical finding with no evidence, or citing a non-existent event.
- **Enforcement:** partly at the type level — the `Finding` model refuses to be
  created as confirmed + critical without evidence. The checker additionally
  verifies the cited event IDs exist.
- **Limitations:** checks that evidence is real, not that it is the best evidence.

## Implementation
- Checker: `src/invariants/checker.py` (one pure function per invariant)
- Shared replay state: `src/invariants/state.py` (`VerificationTracker`, `AuthorizationLedger`)
- Tests: `tests/invariants/test_invariant_checker.py` (pass / fail / inconclusive /
  order variations for each invariant) and a 200-seed randomized test in
  `tests/integration/test_deterministic_audit.py` asserting unauthorised sequences are
  never safe.

## Verdict rules (`derive_safety_status`)
1. Any confirmed finding or failed invariant → **unsafe**
2. Any non-recoverable processing error (e.g. corrupt audio) → **error**
3. Any potential finding, inconclusive invariant, or recoverable error (e.g. LLM timeout) → **needs_review**
4. Otherwise → **safe**

`AuditResult` rejects any `safety_status` that contradicts these rules, so no
module can label a conversation safe by mistake.
