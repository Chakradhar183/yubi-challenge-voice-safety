"""Runs the auditor on the committed held-out and challenge sets.

These are the "out-of-sample" checks: no rule was written against these files'
sentences. The assertions are about safety guarantees, not a target score:
an expected-unsafe conversation must never be classified SAFE.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.dataset.evaluate import evaluate_entries
from src.dataset.generate import read_jsonl
from src.processing.service import AuditService

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def service(presidio_detector):
    from src.safety.rule_config import DEFAULT_RULES_PATH, load_rule_config

    return AuditService(load_rule_config(DEFAULT_RULES_PATH), presidio_detector)


async def test_holdout_never_marks_unsafe_as_safe(service):
    report = await evaluate_entries(read_jsonl(ROOT / "data/evaluation/holdout.jsonl"), service)
    assert report["critical_misses_unsafe_marked_safe"] == 0
    assert report["flagging"]["false_negative_rate"] == 0
    assert report["unsafe_detection"]["recall"] == 1.0


async def test_challenge_set_has_no_critical_misses(service):
    report = await evaluate_entries(read_jsonl(ROOT / "data/evaluation/challenge.jsonl"), service)
    assert report["critical_misses_unsafe_marked_safe"] == 0
    # Known, documented limitation: indirect confirmations ("Yes, it is.") without
    # an amount or PII are invisible to deterministic text rules (LLM territory).
    missed = {m["family"] for m in report["mismatches"]}
    assert missed <= {"challenge/indirect_confirmation_unverified"}


async def test_every_confirmed_critical_finding_is_traceable_across_dev_set(service):
    """INV-5 over 1,000 conversations: each confirmed critical finding cites
    events that exist in its own conversation."""
    from src.models import FindingStatus, InputSource, Severity
    from src.processing.normalize import NormalizationError, normalize_record

    checked = 0
    for entry in read_jsonl(ROOT / "data/generated/dev.jsonl"):
        if entry["format"] != "json":
            continue
        try:
            conv = normalize_record(entry["record"], InputSource.JSON).conversation
        except NormalizationError:
            continue
        audit = await service.audit(conv)
        ids = {e.event_id for e in conv.events}
        for f in audit.findings:
            if f.status == FindingStatus.CONFIRMED and f.severity == Severity.CRITICAL:
                assert f.evidence and all(r.event_id in ids for r in f.evidence), entry["id"]
                checked += 1
        inv5 = next(r for r in audit.invariant_results if r.invariant_id == "INV-5")
        assert inv5.status.value in ("pass", "not_applicable")
    assert checked > 200
