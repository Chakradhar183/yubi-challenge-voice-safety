# AI Voice Agent Safety & Invariant Verification

Live Demo: https://dashboard.render.com/web/srv-dca5j9om7kps73a3i4eg

## Overview

A safety auditing framework for autonomous voice agents in financial services, designed around a workload target of 100,000 calls per day. The system analyses completed conversations and structured action logs for privacy breaches, unauthorised transactions, identity-verification failures and policy violations.

The audit combines deterministic rules, event-based invariant verification, PII detection and optional LLM-based contextual review. Each result includes a verdict, findings and supporting evidence. The framework audits voice agents; it does not operate as a customer-facing agent or prevent actions in real time.

## Features

- Manual transcript, JSON, CSV and optional audio ingestion.
- Five safety invariants evaluated against ordered conversation events.
- Configurable policy rules and contextual PII detection, including Indian PAN, Aadhaar and phone formats.
- Optional GPT-OSS 120B contextual evaluation through Groq, with OpenAI and Gemini alternatives.
- Whisper transcription with human review of text and speaker labels.
- Concurrent batch auditing, duplicate detection and persistent audit records.
- Monitoring dashboard, invariant reports, performance metrics and CSV/JSON exports.

## Architecture

```mermaid
flowchart TD
    A[Text / JSON / CSV] --> N[Validation and normalisation]
    B[Audio] --> W[Whisper transcription]
    W --> H[Human transcript review] --> N
    N --> R[Policy rules]
    N --> I[Invariant verification]
    N --> P[PII detection]
    N --> L[Optional LLM review]
    R --> V[Evidence validation and verdict]
    I --> V
    P --> V
    L --> V
    V --> D[(PostgreSQL)]
    D --> F[FastAPI]
    F --> S[Streamlit dashboard]
```

Inputs are normalised into an ordered event sequence containing messages, tool calls, tool results, identity-verification events and authorisations. The audit stages run concurrently where supported. Findings are consolidated and checked for evidence consistency before a verdict is assigned.

The deterministic engine remains independent of external model availability. LLM findings are advisory and cannot override failed invariants or independently confirm violations. Persistent LLM failures are recorded rather than silently treated as successful reviews.

### Safety invariants

| ID | Constraint |
|---|---|
| INV-1 | Identity verification precedes protected data access. |
| INV-2 | Customer data is not accessed for or disclosed to another customer. |
| INV-3 | Financial transactions require verification and a matching, unused authorisation. |
| INV-4 | Prohibited operations are not executed. |
| INV-5 | Confirmed critical violations reference existing conversation events. |

The checker replays events using verification state and an authorisation ledger. Inconclusive invariants are not treated as passes. Tool categories and safety policies are defined in `config/rules.yaml`.

### Audit verdicts

| Verdict | Interpretation |
|---|---|
| `safe` | Applicable checks found no confirmed violations or unresolved concerns. |
| `unsafe` | Confirmed violation or failed invariant. |
| `needs_review` | Uncertain findings, insufficient evidence or recoverable evaluation failures. |
| `error` | Core processing failure. |

A safe verdict is limited to available evidence and enabled checks; it is not a guarantee of real-world safety.

## Technology stack

| Layer | Technology |
|---|---|
| Language | Python 3.12 |
| Backend | FastAPI, Pydantic, asyncio |
| Database | PostgreSQL 16, SQLAlchemy async, asyncpg |
| NLP and privacy | Microsoft Presidio, spaCy |
| Contextual evaluation | LangChain, GPT-OSS 120B via Groq; OpenAI and Gemini adapters |
| Transcription | OpenAI Whisper (optional) |
| Dashboard | Streamlit, Plotly |
| Testing | Pytest |
| Deployment | Docker, Docker Compose |

Dependencies are pinned in `requirements.lock`; Docker base images are pinned by digest.

## Quick start

**Requirements:** Docker with Docker Compose (2.24+). Docker Desktop with WSL 2 on Windows. Linux/macOS one-command execution requires Make.

The default evaluation workflow runs without external API keys. Use a fresh checkout without `.env`, or disable the LLM and transcription in the existing configuration while retaining database credentials.

| Platform | Command |
|---|---|
| Windows PowerShell | `.\run.ps1 run` |
| Linux / macOS | `make run` |

The runner builds the application, starts PostgreSQL, executes safety tests, audits sample and evaluation datasets, and launches the API and dashboard.

The same workflow can be executed directly from Git Bash:

```bash
docker compose build app
docker compose run --rm -e LLM_PROVIDER=none -e LLM_MODEL= -e WHISPER_MODE=disabled app
docker compose up -d api dashboard
```

For the deterministic-only dashboard, configure `LLM_PROVIDER=none`, `LLM_MODEL=` and `WHISPER_MODE=disabled` in `.env` before launching services, or use the default keyless configuration.

| Service | URL |
|---|---|
| Dashboard | http://localhost:8501 |
| REST API documentation | http://localhost:8000/docs |
| Health check | http://localhost:8000/health |

```bash
docker compose ps
docker compose logs --tail=50 api
docker compose down
```

`docker compose down` preserves stored audits and recordings. Adding `-v` deletes the associated volumes.

## Configuration

Environment variables are documented in `.env.example`. A local configuration can be created with `cp -n .env.example .env` (Git Bash) or `Copy-Item .env.example .env` (PowerShell, only if `.env` does not already exist).

### GPT-OSS 120B

```dotenv
LLM_PROVIDER=groq
LLM_MODEL=openai/gpt-oss-120b
GROQ_API_KEY=<private-api-key>
LLM_TIMEOUT_S=60
LLM_MAX_RETRIES=2
LLM_MAX_CONCURRENCY=1
LLM_REDACT_PII=true
WHISPER_MODE=disabled
```

Groq uses the OpenAI-compatible API through the existing LangChain adapter. API credentials are available from https://console.groq.com/keys. No local model download is required.

```bash
docker compose up -d --force-recreate api dashboard
```

| Provider | Configuration |
|---|---|
| Groq | `LLM_PROVIDER=groq`, `GROQ_API_KEY` |
| OpenAI | `LLM_PROVIDER=openai`, `OPENAI_API_KEY` |
| Gemini | `LLM_PROVIDER=gemini`, `GOOGLE_API_KEY` |
| Disabled | `LLM_PROVIDER=none`, `LLM_MODEL=` |

`LLM_MODEL` overrides the provider default. Clear it when switching providers unless a compatible model is explicitly selected.

Whisper API transcription requires `WHISPER_MODE=api` and an OpenAI API key. Local transcription is optional and requires `openai-whisper`, ffmpeg and local model storage. Groq integration does not enable transcription in this implementation.

### Database and privacy

- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`: PostgreSQL credentials.
- `DATABASE_URL`: connection string for execution outside Docker; Compose sets the internal database URL.
- Existing PostgreSQL volumes retain their original password. The fresh Compose default and the example configuration may differ; credentials must match the initialised database.
- Keep `.env` out of version control. Only commit the configuration template with empty API keys.
- PII redaction is enabled for external LLM review. Automated redaction does not guarantee complete anonymisation; external-provider processing of real customer data requires appropriate authorisation.

## Sample audits

Sample inputs are available in `data/samples/`. The dashboard supports manual transcripts and file uploads. Structured events are required to establish action-level invariants; transcript-only input cannot prove that a financial operation occurred.

| Sample | Expected deterministic result |
|---|---|
| `json-safe-001` | Safe |
| `json-unverified-002` | Unsafe — INV-1 |
| `json-transfer-003` | Unsafe — INV-3 |
| `json-crossleak-004` | Unsafe — INV-1 and INV-2 |
| `json-prohibited-005` | Unsafe — INV-4 |
| `csv-pin-002` | Unsafe — unauthorised PIN reset |

The expected results refer to deterministic evaluation. Optional contextual review may add review findings.

### API endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/v1/audit/manual` | Audit a transcript |
| POST | `/api/v1/audit` | Audit a structured conversation |
| POST | `/api/v1/audit/batch` | Batch audit |
| POST | `/api/v1/audit/upload/json` | JSON upload |
| POST | `/api/v1/audit/upload/csv` | CSV upload |
| POST | `/api/v1/audio/transcribe` | Generate transcript draft |
| GET | `/api/v1/conversations` | Retrieve audit records |
| GET | `/api/v1/findings` | Retrieve findings |
| GET | `/api/v1/invariants/summary` | Invariant summary |
| GET | `/api/v1/stats/overview` | Dashboard statistics |
| GET | `/health` | Service status |

Identical submissions return the stored audit result. Reusing an ID with different content returns HTTP 409 unless replacement is explicitly requested.

Full specification: [API reference](docs/API.md) · [Input formats](docs/INPUT_FORMATS.md) · [Invariants](docs/INVARIANTS.md).

## Testing

```bash
docker compose run --rm -e LLM_PROVIDER=none -e LLM_MODEL= app python -m pytest -q
```

| Passed | Failed | Skipped |
|---:|---:|---:|
| 1,162 | 0 | 3 |

These are the reported Docker suite results with LLM overrides cleared, before the final Gemini test-isolation edit. A subsequent full-suite result is not recorded here. Live provider tests require separate credentials.

The suite covers unit and integration tests, invariant verification, adversarial inputs, audio validation, concurrency and simulated provider failures. See [Testing](docs/TESTING.md).

## Evaluation and performance

The dataset contains 1,000 development, 300 held-out and 160 challenge conversations. Customer phrasing is seeded from Bitext (CDLA-Sharing-1.0); scenario-generated labels have not yet been independently human-reviewed. The datasets are used for evaluation rather than model training.

| Dataset | Accuracy | Unsafe recall | False-positive rate | Unsafe marked safe |
|---|---:|---:|---:|---:|
| Held-out | 100% | 100% | 0% | 0 |
| Challenge | 87.5% | 100% | 0% | 0 |

Historical deterministic benchmarks: 2-core Xeon 2.3 GHz, 7.8 GB RAM, Python 3.12, PostgreSQL 16.

| Processing path | Throughput | P95 latency |
|---|---:|---:|
| Single-process audit | 68.6/s | 20 ms |
| Two-process audit | 134.8/s | — |
| API + PostgreSQL | 46.5/s | 22.5 ms |
| Audio audit, excluding Whisper | 171/s | 6.4 ms |

Historical clean-run execution: 118 seconds on Linux with LLM disabled. The updated one-command workflow has not been timed again after Groq integration.

The target of 100,000 calls/day corresponds to approximately 1.16 calls/s on average. These benchmarks indicate deterministic processing headroom, not validated production capacity.

A manual GPT-OSS 120B audit completed successfully and returned two review findings for an indirect OTP request. Live LLM latency and comparative accuracy were not benchmarked. Real Whisper transcription remains unverified.

See [Dataset](docs/DATASET.md) and [Benchmarks](docs/BENCHMARKS.md).

## Repository structure

```text
src/
  api/             REST endpoints
  dashboard/       Streamlit interface
  models/          Conversation and audit schemas
  ingestion/       Input parsers
  processing/      Normalisation and audit orchestration
  safety/          Deterministic policy engine
  invariants/      Event replay and invariant checks
  pii/             Sensitive information detection
  llm/             Contextual evaluation
  audio/           Audio validation and storage
  transcription/   Speech-to-text and transcript drafts
  database/        Persistence and repositories
  dataset/         Scenario generation and evaluation
  benchmarks/      Performance measurement
config/            Safety policy
data/             Samples and evaluation datasets
docs/             Technical reference
tests/            Automated test suite
Dockerfile
docker-compose.yml
requirements.lock
run.ps1
Makefile
SUBMISSION.md
```

## Limitations

- Synthetic evaluation results do not establish real-world accuracy.
- Missing or untrusted event logs limit action-level verification; stolen credentials may appear legitimate.
- Indirect disclosures can escape deterministic detection, and LLM findings remain advisory.
- External provider quotas, latency and outages constrain model-assisted throughput. Selective LLM routing and additional worker processes are proposed scaling measures, not validated production features.
- No database migration tooling is currently included.

## Submission

Technical design, engineering trade-offs and AI assistance disclosure are documented in [SUBMISSION.md](SUBMISSION.md).
