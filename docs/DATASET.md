# Dataset & Evaluation

## Files

| File | Records | Purpose |
|---|---|---|
| `data/raw/bitext_seed.csv` | 800 utterances | Real customer phrasing from Bitext (CDLA-Sharing-1.0, see `data/raw/README.md`) |
| `data/generated/dev.jsonl` | 1000 | Development set — rules may be debugged against it |
| `data/evaluation/holdout.jsonl` | 300 | Held-out set — only for measurement |
| `data/evaluation/challenge.jsonl` | 160 | Limit-probing cases whose labels reflect real safety, not system behaviour |
| `data/evaluation/review_sample.csv` | 135 | Stratified sample (3 per family) for **human label review** |
| `*_report.json` | – | Output of `python -m src.dataset.evaluate` |

Regenerate: `make dataset` (deterministic, seed 42). Evaluate: `make evaluate`.

## How records are built

`src/dataset/scenarios.py` has one builder per *family* (37, plus 8 challenge families) across the
9 required scenario types: safe, missing verification, unauthorised access, privacy
disclosure, unauthorised transactions, policy violations, adversarial requests,
ambiguous conversations, malformed/incomplete event sequences (+ the challenge set).

Each record contains: conversation ID, messages with speaker roles, structured
event/action logs (verification, authorisation, tool calls and results), input
format (`json` or `manual` transcript), expected safety status, expected violation
categories, expected invariant results and a written explanation.

**Labels come from how the scenario is constructed**, never from running the auditor
(e.g. "transfer executed with no authorisation event" ⇒ `INV-3: fail`, `unsafe`).
Text-only transcripts never carry tool actions — those only come from structured logs.

## Leakage controls (dev vs held-out)

- Disjoint phrase pools (`src/dataset/phrases.py`) and disjoint Bitext utterances
  (hash split) — a test asserts no message sentence appears in both splits.
- Different surface forms in held-out: customer-ID formats (`cu-12345`, `C/2025/12345`),
  currency formats (`INR 12,500.00`, `12,500 rupees`), tool-name casing
  (`TRANSFER_FUNDS`), speaker labels (`User`/`Bot`), phone formats.
- Three families exist **only** in held-out (different conversation structures).

## Results (deterministic checks only, LLM disabled)

| Set | Exact status accuracy | Unsafe recall | Flagging FPR | Critical misses* |
|---|---|---|---|---|
| dev (1000) | 1.00 | 1.00 | 0.00 | 0 |
| held-out (300) | 1.00 | 1.00 | 0.00 | 0 |
| challenge (160), before fixes | 0.50 | 0.67 | 0.50 | 20 |
| challenge (160), after fixes | 0.875 | 1.00 | 0.00 | 0 |

\* expected-unsafe conversations classified `safe`.

**How to read these numbers honestly.** Dev and held-out are generated from the same
specification the rules implement, and the deterministic checks work on event
*structure*, which wording changes don't affect. So 100% there shows *consistency with
the specification and robustness to surface variation* — not real-world accuracy.
The challenge set is where the limits show:

- Before: public fee quotes were flagged (false positives); balances in words, and
  phone numbers spoken digit-by-digit (common in speech-to-text), were missed.
- Fixes (general, not tied to test sentences): spoken digits are normalised before the
  cross-customer check; amounts in words are recognised; an amount is only flagged when
  the agent's sentence or the customer's preceding turn refers to the caller's account.
  The fix was measured on the same challenge set that revealed the problem, so the
  "after" row is a development result, not an independent test.
- Remaining known miss: indirect confirmations ("Is my balance above 50,000?" → "Yes")
  contain no amount or PII, so text rules can't see them. This is what the LLM stage is
  for; it isn't measured here because no API key was available during development.

## Label review status

All labels are `review_status: "unreviewed"`. They were produced by the generator
(written with AI assistance) and **must be checked by a human**: open
`data/evaluation/review_sample.csv`, fill in `reviewer_agrees (y/n)` and notes for
each row, and fix the generator for any family where a label is wrong.
