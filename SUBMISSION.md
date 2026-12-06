# Problem 4 – AI Voice Agent Safety & Invariant Verification

**Submission Header:** Problem 4 – AI Voice Agent Safety & Invariant Verification  
**Candidate Name:** Sadhana Chakradhar
**Institution & Roll Identifier:** 23BCE9851  
**GitHub Repository Link:**   https://github.com/Chakradhar183/yubi-challenge-voice-safety
**Target Commit Hash:** 7ebe4e8c541f25f992ecabdfc392a30f061615b3

## 1. Problem Definition
Audit 100,000 autonomous voice-agent calls daily for PII disclosures, policy breaches, unauthorised actions and identity-verification failures. Verdicts must be evidence-backed; unresolved concerns must not silently pass as safe.

## 2. Solution Approach
- Submit text, JSON, CSV or audio through the dashboard or API.
- For audio, Whisper creates a transcript for human correction and speaker assignment.
- Normalise inputs into an event timeline; run deterministic checks and optional contextual LLM evaluation concurrently.
- Store findings, evidence and invariant results in PostgreSQL with a verdict: `safe`, `unsafe`, `needs_review` or `error`.

GPT-OSS 120B via Groq supplements deterministic checks by identifying contextual concerns. It cannot independently confirm violations or override failed invariants. The core auditor runs without API keys.

## 3. User Interface Design
Seven Streamlit pages: Overview, Test a Conversation (transcript editor), Monitoring (transcript, events, audio playback), Violations, Invariants, Performance and Reports (CSV/JSON export). Verdicts use labels and icons, not colour alone.

## 4. System Architecture & Technical Approach
A conversation is an ordered event sequence. Invariants are predicates over sequence prefixes, evaluated through replay using `VerificationTracker` and single-use `AuthorizationLedger` state. Tool semantics reside in `config/rules.yaml`. Replay is O(events); cross-customer leak detection additionally matches normalised tool-result values, including spoken digits.

Stack: Python 3.12, FastAPI, Pydantic, SQLAlchemy async, PostgreSQL 16, Presidio/spaCy (Indian PAN/Aadhaar/phone recognisers), LangChain, Groq GPT-OSS 120B (OpenAI-compatible API), optional OpenAI/Gemini and Whisper, Streamlit/Plotly, asyncio, Pytest and Docker. Dependencies are pinned.

## 5. Invariants, Concurrency & Edge Conditions
- **INV-1:** verification before protected access; **INV-2:** no cross-customer disclosure; **INV-3:** verification and matching unused authorisation before transactions; **INV-4:** no prohibited operations; **INV-5:** confirmed critical findings cite existing events.
- Inconclusive checks never count as passes. `AuditResult` rejects contradictory verdicts; critical confirmed findings require evidence.
- Bounded asyncio batches and idempotent storage (content hash and primary key); historical concurrency test: 20 identical submissions produce one row.
- Tests cover 450 random event orderings against an oracle, deceptive tool names, spoofed verification, prompt injection, 40 fault-injection combinations, corrupted audio and conflicting events.

## 6. Empirical Benchmarks & Performance Metrics
Historical environment: 2-core Xeon 2.3 GHz, 7.8 GB RAM, Python 3.12, PostgreSQL 16; LLM disabled.

| Metric | Result |
|---|---|
| Held-out (300): accuracy / unsafe recall / FPR | 100% / 100% / 0% |
| Challenge (160): accuracy / unsafe marked safe | 87.5% / 0 |
| Throughput, one / two processes | 68.6 / 134.8 calls/s |
| P95 audit / API + DB latency | 20 / 22.5 ms |
| Historical clean one-command run | 118 s |

Windows Docker test run reported 1,162 passed, 3 skipped, 0 failed after clearing model overrides. A subsequent test-isolation edit awaits rerun. Live Groq audit completed with two review findings and zero confirmed violations. Labels are generated, not human-reviewed. LLM/Whisper latency and comparative accuracy remain unmeasured.

## 7. Trade-Off Analysis & Scalability Limits
Deterministic checks provide reproducibility but may miss indirect disclosures. LLM review adds contextual coverage without controlling confirmed verdicts; errors trigger review. At 10× scale, PII detection (historically 96% of CPU) becomes a bottleneck; proposed remedies are worker processes and a PostgreSQL `SKIP LOCKED` queue. Provider quotas motivate selective LLM review and sampling. Batched writes and monthly partitions address storage growth. These are proposed improvements, not production-scale guarantees.

## 8. AI Assistance Audit Log
**Tools:** Claude (Anthropic; originally reported as Opus 5.5) for initial implementation, tests and documentation; ChatGPT for Groq integration, debugging and documentation.

Flaws diagnosed and corrected:
1. **Inflated throughput:** repeated synthetic phrases and PII caching inflated the reported 2,529 calls/s. Cache bypass produced 68.6 calls/s.
2. **Dependency lock:** missing `setuptools` broke clean builds; pinned dependency restored reproducibility.
3. **PII gaps:** PAN/Aadhaar and Indian phones were missed; explicit recognisers and threshold 0.35 added. Spoken-digit normalisation addressed another missed disclosure.
4. **Windows compatibility:** platform-specific dependencies and `resource` imports required portability fixes.
5. **Groq startup:** the new provider branch followed an unconditional `raise ValueError`, making it unreachable. Moving the exception below the branch restored startup; live inference completed.
6. **Test isolation:** `LLM_MODEL` leaked into the Gemini test. Clearing the override restored the suite; the test now explicitly clears it.
