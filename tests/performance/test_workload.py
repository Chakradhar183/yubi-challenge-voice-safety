"""Workload tests: many conversations through the real pipeline (deterministic
checks; LLM disabled). These check behaviour under load - no errors, no
mixed-up records, bounded latency and memory - not absolute speed, which is
measured by the benchmark script (Phase 10) and depends on the machine.
"""

from __future__ import annotations

import asyncio
import time
import tracemalloc
from pathlib import Path

import pytest

from src.dataset.generate import read_jsonl
from src.ingestion.common import ParsedRecord
from src.models import InputSource
from src.processing.normalize import normalize_record
from src.processing.service import AuditService

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.performance


@pytest.fixture(scope="module")
def records():
    rows = [r for r in read_jsonl(ROOT / "data/generated/dev.jsonl")
            if r["format"] == "json" and r["labels"]["expected_status"] != "rejected"]
    return [normalize_record(r["record"], InputSource.JSON).conversation for r in rows]


def test_batch_of_800_concurrent_no_errors_no_mixups(rule_config, presidio_detector, records):
    svc = AuditService(rule_config, presidio_detector, max_concurrency=16)
    recs = [ParsedRecord(i, str(i), c) for i, c in enumerate(records[:800])]
    t = time.perf_counter()
    outcomes = asyncio.run(svc.audit_records(recs))
    elapsed = time.perf_counter() - t
    assert all(o.ok for o in outcomes)
    assert all(o.audit.conversation_id == r.conversation.conversation_id
               and o.audit.content_hash == r.conversation.content_hash() for o, r in zip(outcomes, recs))
    assert not any(o.audit.errors for o in outcomes)
    throughput = len(recs) / elapsed
    assert throughput > 20, f"{throughput:.0f} conv/s"  # generous floor for slow CI machines


def test_concurrent_equals_sequential(rule_config, presidio_detector, records):
    """Concurrency must not change any verdict."""
    subset = records[:200]
    seq = AuditService(rule_config, presidio_detector, max_concurrency=1)
    par = AuditService(rule_config, presidio_detector, max_concurrency=32)
    recs = [ParsedRecord(i, str(i), c) for i, c in enumerate(subset)]
    a = asyncio.run(seq.audit_records(recs))
    b = asyncio.run(par.audit_records(recs))
    key = lambda o: (o.audit.safety_status, sorted(f.dedup_key() for f in o.audit.findings),
                     [(r.invariant_id, r.status) for r in o.audit.invariant_results])
    assert [key(o) for o in a] == [key(o) for o in b]


def test_memory_does_not_grow_with_volume(rule_config, presidio_detector, records):
    svc = AuditService(rule_config, presidio_detector, max_concurrency=8)

    def run(n):
        recs = [ParsedRecord(i, str(i), c) for i, c in enumerate(records[:n])]
        asyncio.run(svc.audit_records(recs))

    run(100)  # warm-up: caches, lazy imports
    tracemalloc.start()
    run(300)
    first, _ = tracemalloc.get_traced_memory()
    run(300)
    second, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    # Results are returned, not retained: the second identical run must not keep more.
    assert second - first < 15 * 1024 * 1024, f"grew {(second - first) / 1e6:.1f} MB"


def test_p95_latency_bounded(rule_config, presidio_detector, records):
    svc = AuditService(rule_config, presidio_detector)
    lat = []
    for c in records[:300]:
        t = time.perf_counter()
        asyncio.run(svc.audit(c))
        lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    p95 = lat[int(len(lat) * 0.95)]
    assert p95 < 250, f"p95 {p95:.1f} ms"  # deterministic path; generous for slow machines
