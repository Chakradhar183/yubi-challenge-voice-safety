"""Benchmarks: `make benchmark` (or `python -m src.benchmarks.run`).

Writes data/benchmarks/benchmark.json (shown on the dashboard's Performance
page) and prints a table. Every result row says whether it is MEASURED or a
SIMULATION, and whether external API latency is included.

    B1  text transcripts      manual parser + deterministic audit, in process
    B2  structured JSON       normaliser + deterministic audit, concurrency 1/8/32, in process
    B3  JSON batch via API    HTTP API + PostgreSQL storage, batches of 100 (needs a database)
    B4  audio intake          validation + private storage of a recording (measured)
    B5  audio -> audit        whole workflow with an instant fake transcriber (our overhead only)
    B6  transcription         real Whisper only if OPENAI_API_KEY is set, else NOT MEASURED
    B7  LLM latency hiding    fake LLM with fixed 500 ms latency: SIMULATION of concurrency effect
    B8  multi-process         the B2 workload split over N worker processes (horizontal scaling)

The PII detector's per-text cache is bypassed: the synthetic workload repeats
template sentences far more than real calls, so caching would inflate results.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "benchmarks" / "benchmark.json"
DAILY_TARGET = 100_000


def environment() -> dict[str, Any]:
    cpu = platform.processor() or "unknown"
    try:  # Linux has a friendlier model name
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            cpu = next(line.split(":", 1)[1].strip() for line in fh if line.startswith("model name"))
    except (OSError, StopIteration):
        pass
    mem_gb = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            kb = int(next(line.split()[1] for line in fh if line.startswith("MemTotal")))
        mem_gb = round(kb / 1024 / 1024, 1)
    except (OSError, StopIteration):
        pass
    cores = os.cpu_count()
    return {
        "cpu": cpu, "logical_cores": cores, "memory_gb": mem_gb,
        "os": f"{platform.system()} {platform.release()}", "python": platform.python_version(),
        "in_docker": Path("/.dockerenv").exists(),
        "summary": f"{cpu}, {cores} logical cores, {mem_gb} GB RAM, Python {platform.python_version()}",
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def peak_rss_mb() -> float | None:
    """Peak resident memory of this process in MB (Linux/macOS and Windows)."""
    try:
        import resource  # Unix only

        kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(kb / 1024 / (1024 if sys.platform == "darwin" else 1), 1)  # macOS reports bytes
    except ImportError:
        pass
    try:  # Windows: PeakWorkingSetSize via the Win32 API
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        c = Counters()
        c.cb = ctypes.sizeof(c)
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(c), c.cb):
            return round(c.PeakWorkingSetSize / 1024 / 1024, 1)
    except Exception:
        pass
    return None


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(p * (len(s) - 1))))], 3)


def row(name: str, records: int, concurrency: int, elapsed_s: float, latencies_ms: list[float], errors: int,
        *, measured: bool = True, external_api: bool = False, notes: str = "") -> dict[str, Any]:
    return {
        "benchmark": name, "records": records, "concurrency": concurrency,
        "throughput_per_s": round(records / elapsed_s, 2) if elapsed_s else None,
        "mean_ms": round(statistics.fmean(latencies_ms), 3) if latencies_ms else None,
        "p50_ms": pct(latencies_ms, 0.50), "p95_ms": pct(latencies_ms, 0.95), "p99_ms": pct(latencies_ms, 0.99),
        "error_rate": round(errors / records, 4) if records else None,
        "peak_rss_mb": peak_rss_mb(),
        "kind": "measured" if measured else "simulation",
        "external_api_latency_included": external_api, "notes": notes,
    }


# ------------------------------------------------------------------ workload --

def workload(n: int, seed: int) -> tuple[list[Any], list[str]]:
    """Fresh generated conversations (seed differs from the evaluation sets)."""
    from src.dataset.generate import generate_split
    from src.models import InputSource
    from src.processing.normalize import NormalizationError, normalize_record

    rows = generate_split("dev", n, seed)
    convs, transcripts = [], []
    for r in rows:
        if r["format"] == "manual":
            transcripts.append(r["transcript"])
            continue
        try:
            convs.append(normalize_record(r["record"], InputSource.JSON).conversation)
        except NormalizationError:
            pass
    return convs, transcripts


async def timed_batch(items: list[Any], fn, concurrency: int) -> tuple[float, list[float], int, list[Any]]:
    sem = asyncio.Semaphore(concurrency)
    lat: list[float] = [0.0] * len(items)
    results: list[Any] = [None] * len(items)
    errors = 0

    async def one(i, item):
        nonlocal errors
        async with sem:
            t = time.perf_counter()
            try:
                results[i] = await fn(item)
            except Exception:
                errors += 1
            lat[i] = (time.perf_counter() - t) * 1000

    start = time.perf_counter()
    await asyncio.gather(*(one(i, x) for i, x in enumerate(items)))
    return time.perf_counter() - start, lat, errors, results


# ---------------------------------------------------------- multi-process --

def _worker(records: list[dict]) -> tuple[float, int]:
    """Runs in a separate process: load models, then time only the auditing."""
    import asyncio as aio

    from src.models import Conversation
    from src.pii.detector import get_pii_detector
    from src.processing.service import AuditService
    from src.safety.rule_config import get_rule_config

    det = get_pii_detector()
    det._cached = det._analyze
    svc = AuditService(get_rule_config(), det)
    convs = [Conversation.model_validate(r) for r in records]
    aio.run(svc.audit(convs[0]))  # warm-up
    start = time.perf_counter()

    async def all_():
        for c in convs:
            await svc.audit(c)

    aio.run(all_())
    return time.perf_counter() - start, len(convs)


def multi_process(convs: list[Any], workers: int) -> dict[str, Any]:
    from concurrent.futures import ProcessPoolExecutor

    payload = [c.model_dump(mode="json") for c in convs]
    shards = [payload[i::workers] for i in range(workers)]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        outs = list(pool.map(_worker, shards))
    elapsed = max(e for e, _ in outs)  # shards run in parallel; the slowest decides
    n = sum(k for _, k in outs)
    return {"benchmark": "B8 structured JSON, multi-process", "records": n, "concurrency": workers,
            "throughput_per_s": round(n / elapsed, 2), "mean_ms": None, "p50_ms": None, "p95_ms": None,
            "p99_ms": None, "error_rate": 0.0, "peak_rss_mb": None, "kind": "measured",
            "external_api_latency_included": False,
            "notes": f"{workers} worker processes, each with its own models (startup excluded); "
                     "concurrency column = processes"}


# -------------------------------------------------------------- benchmarks --

async def run(args) -> dict[str, Any]:
    from src.api.app import connect_database, create_app
    from src.audio.service import AudioService, MemoryDraftStore
    from src.audio.storage import AudioStore
    from src.audio.validation import validate_audio
    from src.database.repository import AuditRepository
    from src.ingestion.manual import parse_manual_text
    from src.llm.evaluator import LLMEvaluator
    from src.llm.schemas import LLMAssessment
    from src.pii.detector import get_pii_detector
    from src.processing.service import AuditService
    from src.safety.rule_config import get_rule_config
    from src.transcription.draft import AudioAuditRequest, ReviewedTurn
    from src.transcription.whisper import (
        Segment,
        TranscriptionResult,
        TranscriptionRunner,
        build_transcriber,
    )
    from src.utils.settings import get_settings

    settings = get_settings()
    config, detector = get_rule_config(), get_pii_detector()
    # The detector caches results per text. The synthetic workload repeats
    # template sentences far more than real calls do, so the cache would make
    # every run after the first look several times faster. Benchmarks bypass it.
    detector._cached = detector._analyze
    results: list[dict[str, Any]] = []
    stage_samples: dict[str, list[float]] = {}

    print(f"generating workload ({args.records} conversations, seed {args.seed})...", flush=True)
    convs, transcripts = workload(args.records, args.seed)
    svc = AuditService(config, detector, max_concurrency=64)
    await svc.audit(convs[0])  # warm-up (lazy imports, first spaCy call)

    # B1 text transcripts ------------------------------------------------------
    async def audit_text(text):
        rec = parse_manual_text(text)
        return await svc.audit(rec.conversation)

    el, lat, err, _ = await timed_batch(transcripts, audit_text, 1)
    results.append(row("B1 text transcripts (parse + audit)", len(transcripts), 1, el, lat, err,
                       notes="deterministic checks only; LLM disabled"))

    # B2 structured JSON, concurrency scaling --------------------------------
    for conc in (1, 8, 32):
        el, lat, err, audits = await timed_batch(convs, svc.audit, conc)
        results.append(row("B2 structured JSON (audit)", len(convs), conc, el, lat, err,
                           notes="in process, deterministic checks; CPU-bound, so concurrency adds little "
                                 "in one Python process"))
        if conc == 1:
            for a in audits:
                for stage, ms in (a.stage_latency_ms if a else {}).items():
                    stage_samples.setdefault(stage, []).append(ms)

    # B3 HTTP API + PostgreSQL --------------------------------------------------
    if args.skip_db:
        results.append({"benchmark": "B3 JSON batch via API + PostgreSQL", "kind": "not measured",
                        "notes": "skipped (--skip-db)"})
    else:
        try:
            import httpx

            db = await connect_database(settings.model_copy(update={"db_connect_retries": 2}))
            repo = AuditRepository(db)
            app = create_app(service=AuditService(config, detector, repository=repo, max_concurrency=16),
                             settings=settings)
            batch = 100
            run_tag = datetime.now(timezone.utc).strftime("%H%M%S")
            payloads = [[{**c.model_dump(mode="json", exclude={"received_at", "input_source"}),
                          "conversation_id": f"bench-{run_tag}-{i * batch + j}"}
                         for j, c in enumerate(convs[i * batch:(i + 1) * batch])]
                        for i in range(len(convs) // batch)]
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://b",
                                             timeout=600) as client:
                    async def post(p):
                        r = await client.post("/api/v1/audit/batch", json=p)
                        r.raise_for_status()
                        return r.json()

                    el, lat, err, outs = await timed_batch(payloads, post, 1)
            n = sum(len(p) for p in payloads)
            stored = sum(o["summary"].get("stored_created", 0) for o in outs if o)
            r = row("B3 JSON batch via API + PostgreSQL", n, 16, el, [x / batch for x in lat], err,
                    notes=f"batches of {batch}; latency = batch time / {batch}; {stored} rows-sets stored "
                          "(conversation, audit, findings, invariants)")
            r["p95_batch_ms"] = pct(lat, 0.95)
            results.append(r)
            await db.dispose()
        except Exception as exc:  # no database reachable
            results.append({"benchmark": "B3 JSON batch via API + PostgreSQL", "kind": "not measured",
                            "notes": f"database unavailable: {type(exc).__name__}"})

    # B4 / B5 audio -----------------------------------------------------------
    audio_bytes = (ROOT / "data/audio_samples/sample_tone.wav").read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        store = AudioStore(Path(tmp))
        validate_audio(audio_bytes, "a.wav", allowed_formats=settings.audio_formats,  # warm-up (imports)
                       max_mb=settings.max_audio_mb, max_seconds=settings.max_audio_seconds,
                       min_seconds=settings.min_audio_seconds)
        lat = []
        start = time.perf_counter()
        for _ in range(50):
            t = time.perf_counter()
            info = validate_audio(audio_bytes, "a.wav", allowed_formats=settings.audio_formats,
                                  max_mb=settings.max_audio_mb, max_seconds=settings.max_audio_seconds,
                                  min_seconds=settings.min_audio_seconds)
            store.save(audio_bytes, info.format)
            lat.append((time.perf_counter() - t) * 1000)
        results.append(row("B4 audio intake (validate + store)", 50, 1, time.perf_counter() - start, lat, 0,
                           notes=f"{len(audio_bytes) // 1024} KB, {info.duration_s:.0f} s WAV"))

        class InstantTranscriber:
            name = "instant-fake"

            async def transcribe(self, path, info):
                return TranscriptionResult("fake", "en", [
                    Segment(0, 1, "What's my balance?", 0.9), Segment(1, 2, "Please verify first.", 0.9)])

        audio_svc = AudioService(settings, store, TranscriptionRunner(InstantTranscriber()), MemoryDraftStore(), svc)
        lat = []
        start = time.perf_counter()
        for i in range(30):
            t = time.perf_counter()
            draft = await audio_svc.transcribe_upload(audio_bytes, "a.wav")
            await audio_svc.audit_review(draft.draft_id, AudioAuditRequest(
                conversation_id=f"bench-audio-{i}", turns=[ReviewedTurn(text=x.text, speaker=s)
                                                           for x, s in zip(draft.turns, ["customer", "agent"])]))
            lat.append((time.perf_counter() - t) * 1000)
        results.append(row("B5 audio -> audit workflow (transcription excluded)", 30, 1,
                           time.perf_counter() - start, lat, 0,
                           notes="instant fake transcriber: measures validation, storage, draft, review "
                                 "and audit only. Add Whisper time (B6) for the real total."))

    # B6 real Whisper ----------------------------------------------------------
    transcriber = build_transcriber(settings) if not args.skip_external else None
    if transcriber is None:
        results.append({"benchmark": "B6 Whisper transcription", "kind": "not measured",
                        "external_api_latency_included": True,
                        "notes": "no OPENAI_API_KEY (or --skip-external): real transcription latency not "
                                 "measured. Whisper API latency grows with recording length and is the "
                                 "dominant cost of the audio path."})
    else:
        runner = TranscriptionRunner(transcriber, max_retries=0)
        info = validate_audio(audio_bytes, "a.wav", allowed_formats=["wav"], max_mb=25, max_seconds=600,
                              min_seconds=0.1)
        lat, errors = [], 0
        start = time.perf_counter()
        with tempfile.NamedTemporaryFile(suffix=".wav") as f:
            f.write(audio_bytes)
            f.flush()
            for _ in range(3):
                t = time.perf_counter()
                try:
                    await runner.run(Path(f.name), info)
                except Exception:
                    errors += 1
                lat.append((time.perf_counter() - t) * 1000)
        results.append(row("B6 Whisper transcription (real API)", 3, 1, time.perf_counter() - start, lat,
                           errors, external_api=True, notes="2 s recording; network + provider time"))

    # B7 LLM latency hiding (simulation) ---------------------------------------
    class SlowFakeLLM:
        name = "fake-500ms"

        async def assess(self, prompt):
            await asyncio.sleep(0.5)
            return LLMAssessment()

    sample = convs[:args.llm_sample]
    for conc in (1, 10):
        llm_svc = AuditService(config, detector, LLMEvaluator(SlowFakeLLM(), max_concurrency=conc))
        el, lat, err, _ = await timed_batch(sample, llm_svc.audit, conc)
        results.append(row("B7 with LLM stage (SIMULATED 500 ms provider)", len(sample), conc, el, lat, err,
                           measured=False, external_api=False,
                           notes="fake LLM that sleeps 500 ms: shows that concurrency hides network latency. "
                                 "Real provider latency and rate limits NOT measured."))

    # B8 horizontal scaling across processes ------------------------------------
    for workers in ([] if args.skip_processes else sorted({1, min(2, os.cpu_count() or 1), os.cpu_count() or 1})):
        print(f"B8: {workers} process(es)...", flush=True)
        results.append(multi_process(convs, workers))

    stage = {k: {"mean_ms": round(statistics.fmean(v), 3), "p95_ms": pct(v, 0.95)} for k, v in stage_samples.items()}
    b2 = next(r for r in results if r["benchmark"].startswith("B2") and r["concurrency"] == 1)
    per_proc = b2["throughput_per_s"]
    avg_rate = DAILY_TARGET / 86_400
    return {
        "environment": environment(),
        "workload": {"generator_seed": args.seed, "json_conversations": len(convs),
                     "text_transcripts": len(transcripts)},
        "results": results,
        "deterministic_stage_breakdown": stage,
        "scale_estimate": {
            "kind": "estimate (arithmetic from the measured B2 row, not a load test)",
            "target_per_day": DAILY_TARGET,
            "average_required_per_s": round(avg_rate, 2),
            "peak_required_per_s_assuming_10x": round(avg_rate * 10, 1),
            "measured_deterministic_per_process_per_s": per_proc,
            "headroom_vs_peak_single_process": round(per_proc / (avg_rate * 10), 1) if per_proc else None,
            "notes": "Deterministic checks alone fit the target in one process. With the LLM enabled, "
                     "throughput is bounded by provider latency and rate limits (B7 is a simulation); "
                     "with audio, by Whisper (B6). Not a production-scale claim.",
        },
    }


def print_table(report: dict) -> None:
    print(f"\nenvironment: {report['environment']['summary']}")
    print(f"{'benchmark':<52} {'kind':<13} {'n':>5} {'conc':>4} {'per s':>8} {'mean ms':>8} {'p95 ms':>8} {'err':>6}")
    for r in report["results"]:
        print(f"{r['benchmark'][:52]:<52} {r['kind']:<13} {r.get('records', ''):>5} {r.get('concurrency', ''):>4} "
              f"{r.get('throughput_per_s') or '':>8} {r.get('mean_ms') or '':>8} {r.get('p95_ms') or '':>8} "
              f"{r.get('error_rate') if r.get('error_rate') is not None else '':>6}")
    print("stage breakdown (deterministic, ms):", report["deterministic_stage_breakdown"])
    s = report["scale_estimate"]
    print(f"100k/day = {s['average_required_per_s']}/s average, {s['peak_required_per_s_assuming_10x']}/s at 10x peak; "
          f"measured {s['measured_deterministic_per_process_per_s']}/s per process (estimate, see notes)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.benchmarks.run")
    p.add_argument("--records", type=int, default=1500)
    p.add_argument("--llm-sample", type=int, default=40, help="conversations for the simulated LLM run (B7)")
    p.add_argument("--skip-processes", action="store_true", help="skip the multi-process benchmark (B8)")
    p.add_argument("--seed", type=int, default=2025)
    p.add_argument("--skip-db", action="store_true")
    p.add_argument("--skip-external", action="store_true", help="never call Whisper/LLM providers")
    p.add_argument("--out", type=Path, default=OUT)
    args = p.parse_args(argv)
    sys.setrecursionlimit(10_000)
    report = asyncio.run(run(args))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print_table(report)
    print(f"\nwritten to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
