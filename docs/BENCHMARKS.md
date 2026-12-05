# Benchmarks

Run: `make benchmark` (or `python -m src.benchmarks.run`). Results: `data/benchmarks/benchmark.json`
(also shown on the dashboard's Performance page). Every row is labelled **measured**,
**simulation** or **not measured**, and says whether external API latency is included.

## Environment of the committed results

Intel(R) Xeon(R) Processor @ 2.30GHz, 2 logical cores, 7.8 GB RAM, Python 3.13.18; Linux 6.18.44-fc-v1252; run 2026-12-04T09:33:34+00:00. PostgreSQL 16 on the same
machine. Workload: 1220 structured conversations and
259 text transcripts freshly generated with seed 2025
(not the evaluation sets). LLM disabled and no Whisper key, unless a row says otherwise.
The PII detector's per-text cache is **bypassed**: the synthetic workload repeats template
sentences far more than real calls do, and with the cache on, results were ~5.5× better than
reality (see *How these numbers were corrected*).

## Results

| # | Benchmark | Kind | n | Concurrency | Throughput /s | Mean ms | P95 ms | Errors |
|---|---|---|---|---|---|---|---|---|
| B1 | text transcripts (parse + audit) | measured | 259 | 1 | 119.88 | 8.327 | 13.245 | 0.0 |
| B2 | structured JSON (audit) | measured | 1220 | 1 | 68.58 | 14.563 | 20.404 | 0.0 |
| B2 | structured JSON (audit) | measured | 1220 | 8 | 63.99 | 124.71 | 179.123 | 0.0 |
| B2 | structured JSON (audit) | measured | 1220 | 32 | 64.14 | 493.417 | 571.264 | 0.0 |
| B3 | JSON batch via API + PostgreSQL | measured | 1200 | 16 | 46.52 | 21.482 | 22.509 | 0.0 |
| B4 | audio intake (validate + store) | measured | 50 | 1 | 6968.51 | 0.12 | 0.161 | 0.0 |
| B5 | audio -> audit workflow (transcription excluded) | measured | 30 | 1 | 170.93 | 5.85 | 6.43 | 0.0 |
| B6 | Whisper transcription | not measured |  |  |  |  |  |  |
| B7 | with LLM stage (SIMULATED 500 ms provider) | simulation | 40 | 1 | 1.88 | 530.693 | 550.021 | 0.0 |
| B7 | with LLM stage (SIMULATED 500 ms provider) | simulation | 40 | 10 | 16.15 | 586.079 | 723.406 | 0.0 |
| B8 | structured JSON, multi-process | measured | 1220 | 1 | 75.09 |  |  | 0.0 |
| B8 | structured JSON, multi-process | measured | 1220 | 2 | 134.77 |  |  | 0.0 |

Latency per conversation in B3 is batch time ÷ 100. B8's concurrency column is the number of
worker processes.

### Where the time goes (deterministic path, B2, per conversation)

| Stage | Mean ms | P95 ms |
|---|---|---|
| PII detection (Presidio + spaCy) | 13.923 | 19.716 |
| Invariant checks | 0.145 | 0.333 |
| Rules | 0.069 | 0.1 |

Transcription, LLM and deterministic latencies are reported separately: B6 (Whisper), B7 (LLM,
simulated) and the table above (deterministic).

## Reading the results

- **PII detection is ~96% of deterministic processing time.** Invariants and rules together take
  about 0.2 ms.
- **More asyncio concurrency doesn't add throughput** (B2: ~68/s at 1, 8 or 32): the work is
  CPU-bound under Python's GIL and the spaCy pipeline is serialised. Concurrency only adds queueing
  time (P95 rises from ~20 ms to ~570 ms). It *does* help where time is spent waiting on the network:
  in B7 a simulated 500 ms LLM gives 1.9/s sequentially and 16/s with 10 in flight.
- **More processes do add throughput:** B8 goes from 75.09/s with 1 process to
  134.77/s with 2 on this 2-core machine.
- **Storage costs about a third:** B3 (HTTP + PostgreSQL writes of conversation, audit, findings and
  invariant rows) reaches 46.52/s against 68.58/s in process.
- **Audio overhead is small** without transcription (B5: ~6 ms per recording for validation,
  storage, draft, review and audit). **Whisper is not measured** (no API key); it will dominate the
  audio path, and its latency grows with recording length.

## The 100,000 calls/day target (estimate, not a load test)

100,000/day is 1.16/s on average, or 11.6/s
if peak traffic is 10× the average. The measured deterministic path (68.58/s
per process, 46.52/s through the API with storage) covers that peak on one
process. This does **not** show that the full system handles production load: with the LLM enabled,
throughput is limited by provider latency and rate limits (only simulated here). With audio, it is
limited by Whisper (not measured). This estimate also doesn't cover a sustained multi-hour run, or a
database holding months of data.

## How these numbers were corrected

The first run reported B2 at 375/s (1 worker) and 2,529/s (8 workers): a 6.7× speed-up on 2 cores,
which is impossible for CPU-bound work. The PII detector's cache was warm from earlier passes, and
the synthetic workload repeats template sentences, so most texts were cache hits. With the cache
bypassed, the honest figure is ~68/s. Production traffic would see little benefit from that cache,
because real calls rarely repeat whole sentences.
