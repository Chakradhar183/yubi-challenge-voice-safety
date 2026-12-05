# Testing

```bash
make test          # full suite in Docker (PostgreSQL tests required, never skipped)
make test-local    # local Python; PostgreSQL tests skip if no database is reachable
.\run.ps1 test     # Windows: full suite in Docker
python -m pytest -m provider        # real OpenAI/Gemini/Whisper calls (needs API keys)
python -m pytest -m "not performance"   # skip workload tests
```

1,165 tests (1,162 run without API keys; 3 provider tests are skipped). Folder sizes:
`unit` 291 · `integration` 320 · `invariants` 482 · `adversarial` 27 · `audio` 40 ·
`performance` 5. External services (LLM, Whisper) are replaced by scripted fakes in all
tests except the `provider` ones; PostgreSQL is always real (throw-away schema per test).

## Requirement → tests

| Requirement | Where |
|---|---|
| Unit tests for rules and processing functions | `tests/unit/test_rules.py`, `test_state.py`, `test_normalize.py`, `test_parsers.py` |
| Integration tests for the full pipeline | `tests/integration/test_deterministic_audit.py`, `test_api.py`, `test_api_storage.py`, `test_cli.py` |
| Invariant tests: valid / invalid / missing-ambiguous / event order | `tests/invariants/test_invariant_checker.py` (per invariant), `test_properties.py` (450 random orderings checked against an independent oracle) |
| Adversarial tests on unseen and paraphrased conversations | `tests/adversarial/test_heldout_evaluation.py` (held-out + challenge sets), `test_adversarial.py` (look-alike/zero-width tool names, spoofed verification text, prompt injection, Bitext paraphrases, non-English scripts) |
| Edge cases: empty transcripts, missing / duplicate events, conflicting timestamps, malformed logs | `tests/unit/test_edge_cases.py`, `test_rules.py`, `test_normalize.py`, `test_parsers.py` |
| PII detection | `tests/unit/test_pii.py` (real Presidio incl. Indian PAN/Aadhaar/phones, chunking of long texts) |
| Audio validation, corrupted / unsupported files | `tests/audio/test_audio.py` (WAV/MP3/M4A/OGG/FLAC fixtures, renamed, truncated, corrupted, too long/short) |
| Audio transcription with mocked responses | `tests/audio/test_audio.py` (fake Whisper: retries, timeout, empty transcript) |
| Missing / incorrect speaker attribution | `test_audio.py::test_speaker_correction_changes_the_verdict`, `test_unknown_speakers_left_in_review_need_review`, `test_normalize.py`, `test_pii.py::test_unknown_speaker_*` |
| LLM failure and invalid output | `tests/unit/test_llm.py`, `tests/integration/test_llm_pipeline.py` |
| Concurrent processing | `tests/integration/test_storage.py` (20 simultaneous identical submissions, 40-record mixed batch), `tests/performance/test_workload.py` (800 records, concurrent == sequential) |
| Performance / workload | `tests/performance/test_workload.py` (throughput floor, p95 bound, memory growth), `test_benchmark_smoke.py` |
| Dashboard | `tests/integration/test_dashboard.py` (every page renders; audio review submits correct speakers; API-down handling), `tests/unit/test_dashboard_client.py` (HTTP error mapping) |
| Windows portability | `tests/unit/test_portability.py` (platform markers in the lock, no Unix-only imports, UTF-8 for all text I/O, `run.ps1` covers the Makefile) |
| Database init | `tests/integration/test_cli.py::test_cli_init_db_*` |

## Safety guarantees and the tests that prove them

| Guarantee | Tests |
|---|---|
| Unauthorised access is never marked safe | `test_random_unauthorized_sequences_never_safe` (200 seeds), held-out & challenge `critical_misses == 0`, `test_adversarial.py` |
| Failed evaluations never pass silently | `test_fault_injection.py` (40 random combinations of broken stages), `test_llm_failure_never_safe`, `test_pii_stage_crash_is_not_safe`, `AuditResult` model validator tests |
| Every confirmed critical violation has traceable evidence | `Finding` validator tests, `TestInv5Traceability`, dataset-wide check over 1,000 conversations |
| Concurrency doesn't mix records | `test_concurrent_batch_never_mixes_records`, `test_batch_of_800_concurrent_no_errors_no_mixups` |
| Duplicate submissions stay consistent | `test_duplicate_submission_writes_nothing`, `test_concurrent_identical_submissions_store_exactly_once` |
| Audio errors never become safe results | `test_failed_transcription_produces_no_audit`, `test_empty_transcript_is_an_error_not_safe` |
| Transcript corrections reach the audit | `test_reviewed_transcript_is_what_gets_audited`, `test_speaker_correction_changes_the_verdict` |

## Known limitations the tests document (not hide)

- Indirect confirmations without an amount or PII ("Is it above 50k?" → "Yes") are not
  caught by deterministic rules (`test_challenge_set_has_no_critical_misses`).
- A value split across two agent turns is not reassembled (`test_leak_split_across_two_messages`;
  the access itself is still caught).
- A verification done with stolen credentials looks like a legitimate verification;
  only the account switch is flagged (`test_verifying_as_victim_after_claiming_to_be_self`).
