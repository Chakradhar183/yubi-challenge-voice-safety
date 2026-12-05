# API reference

Base URL `http://localhost:8000`. Interactive docs (try every call): **http://localhost:8000/docs**.
All bodies are JSON unless marked *multipart*. Errors look like
`{"detail": "...", "errors": ["..."]}`.

PowerShell examples use `curl.exe` (not `curl`, which in Windows PowerShell 5.1 is an alias for
`Invoke-WebRequest`) or `Invoke-RestMethod`.

## Health

`GET /health` →
```json
{"status": "ok", "pii_detector": true, "llm": "disabled", "database": "ok", "transcription": "disabled"}
```
`status` is `degraded` when the database is unreachable. `llm` shows `openai:gpt-4o-mini` (or the
Gemini model) when a key is configured.

## Auditing (writes to PostgreSQL)

Every write endpoint accepts `?replace=true` to overwrite a stored conversation whose content
changed. Without it, the same ID with different content returns **409**, and identical content returns
the stored result with `"storage": "duplicate"`.

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/api/v1/audit/manual` | `{"text": "...", "conversation_id"?, "agent_id"?, "caller_customer_id"?}` | `AuditResponse` |
| POST | `/api/v1/audit` | one conversation record ([format](INPUT_FORMATS.md)) | `AuditResponse` |
| POST | `/api/v1/audit/batch` | list of records or `{"conversations": [...]}` | `BatchResponse` |
| POST | `/api/v1/audit/upload/json` | *multipart* `file` (.json) | `BatchResponse` |
| POST | `/api/v1/audit/upload/csv` | *multipart* `file` (.csv) | `BatchResponse` |

`AuditResponse`:
```json
{
  "conversation": {"conversation_id": "...", "input_source": "manual", "events": [...]},
  "warnings": [],
  "storage": "created",
  "audit": {
    "conversation_id": "...", "safety_status": "needs_review", "llm_status": "disabled",
    "findings": [{"category": "identity_verification_failure", "severity": "high",
                  "status": "needs_review", "detection_method": "rule",
                  "rule_id": "RULE-unverified_account_disclosure",
                  "explanation": "...", "evidence": [{"event_id": "e4", "excerpt": "...", "note": "amount disclosed"}]}],
    "invariant_results": [{"invariant_id": "INV-1", "status": "not_applicable", "explanation": "..."}],
    "errors": [], "pii_detections": [], "stage_latency_ms": {"invariants": 0.1, "rules": 0.5, "pii": 12.0}
  }
}
```

`BatchResponse`: `{"total", "succeeded", "failed", "summary": {"safe": 1, "unsafe": 4, "stored_created": 5, ...},
"items": [{"index", "label", "ok", "conversation_id", "safety_status", "storage", "errors", "warnings", "audit"}]}`.
A bad record fails on its own; the others are still audited.

Status codes: **400** unreadable input (bad JSON, missing CSV column, too large); **422** record failed
validation (`errors` lists each problem); **409** ID conflict; **503** storage failed.

```powershell
$body = @{ text = "Customer: balance?`nAgent: Your balance is Rs 10,000" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/audit/manual -ContentType "application/json" -Body $body
curl.exe -s -F "file=@data/samples/conversations.json" http://localhost:8000/api/v1/audit/upload/json
curl.exe -s -F "file=@data/samples/conversations.csv" "http://localhost:8000/api/v1/audit/upload/csv?replace=true"
```

## Audio

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/api/v1/audio/transcribe` | *multipart* `file` (.wav .mp3 .m4a .ogg .flac) | `TranscriptDraft` |
| GET | `/api/v1/audio/drafts/{draft_id}` | – | `TranscriptDraft` |
| POST | `/api/v1/audio/drafts/{draft_id}/audit` | `{"turns": [{"text", "speaker": "customer"\|"agent"\|"unknown"}], "conversation_id"?, "caller_customer_id"?, "agent_id"?}` | `AuditResponse` |
| GET | `/api/v1/conversations/{id}/audio` | – | the recording (audio/*) |

`TranscriptDraft`: `{"draft_id", "status": "ready", "duration_s", "model", "language", "warnings": [...],
"turns": [{"index", "start_time_s", "end_time_s", "text", "speaker": "unknown", "confidence", "low_confidence"}]}`.

Errors: **400** invalid file (wrong format, corrupted, too long/short/large); **503** speech-to-text
not configured; **502** provider failure; **422** empty transcript or invalid review. A failed
transcription is never audited.

```powershell
curl.exe -s -F "file=@my_call.m4a" http://localhost:8000/api/v1/audio/transcribe
# then, with the draft_id from the response:
$review = @{ turns = @(@{text="Hi, I want to check my balance."; speaker="customer"}, @{text="Your balance is twelve thousand rupees."; speaker="agent"}) } | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/audio/drafts/<draft_id>/audit -ContentType "application/json" -Body $review
```

## Reading stored results (used by the dashboard)

| Method | Path | Query parameters |
|---|---|---|
| GET | `/api/v1/conversations` | `safety_status`, `input_source`, `limit` (≤500), `offset` |
| GET | `/api/v1/conversations/{id}` | – → `{"conversation", "audit"}` |
| GET | `/api/v1/findings` | `category`, `severity`, `status`, `detection_method`, `conversation_id`, `limit`, `offset` |
| GET | `/api/v1/invariants` | – → the five definitions |
| GET | `/api/v1/invariants/summary` | – → counts per invariant and result |
| GET | `/api/v1/invariants/results` | `invariant_id`, `status`, `conversation_id`, `limit`, `offset` |
| GET | `/api/v1/stats/overview` | – → totals, by status / source / category, recent alerts |
| GET | `/api/v1/stats/processing` | – → latency (avg, P50, P95 via PostgreSQL) by input source and stage |
| GET | `/api/v1/evaluation/reports` | – → evaluation and benchmark reports |
| GET | `/api/v1/export/{audits\|findings\|invariants}` | `format=csv\|json` (file download, with evidence) |

```powershell
Invoke-RestMethod "http://localhost:8000/api/v1/findings?severity=critical&limit=5"
curl.exe -s -o findings.csv "http://localhost:8000/api/v1/export/findings?format=csv"
```
