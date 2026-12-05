"""PostgreSQL storage: idempotency, conflicts, concurrency and read queries.

Runs against a real PostgreSQL (never SQLite); each test uses its own schema.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from src.database.repository import AuditRepository, ConversationConflict, StorageStatus
from src.database.tables import AuditRow, ConversationRow, FindingRow, InvariantResultRow
from src.ingestion.common import ParsedRecord
from src.llm.evaluator import LLMEvaluator
from src.llm.schemas import LLMAssessment
from src.processing.service import AuditService
from tests.conftest import auth, call, conv, msg, result, verify
from tests.unit.test_llm import FakeBackend


def safe_conv(cid="c-safe", customer="C1"):
    return conv(
        msg(1, "customer", "balance?"), verify(2, customer), call(3, "get_account_balance", customer),
        result(4, "get_account_balance", customer, {"balance": 900}, parent="e3"),
        msg(5, "agent", "Your balance is Rs 900."),
        conversation_id=cid, caller_customer_id=customer, input_source="json",
    )


def unsafe_conv(cid="c-unsafe"):
    return conv(verify(1), call(2, "transfer_funds"), conversation_id=cid)


async def count(db, table, **where) -> int:
    q = select(func.count()).select_from(table)
    for k, v in where.items():
        q = q.where(getattr(table, k) == v)
    async with db.sessions() as s:
        return await s.scalar(q)


@pytest.fixture
def service(rule_config, presidio_detector, repo):
    return AuditService(rule_config, presidio_detector, repository=repo, max_concurrency=8)


# ------------------------------------------------------------- writes -----

async def test_save_and_read_back(service, repo):
    c = unsafe_conv()
    audit, status = await service.process(c)
    assert status == StorageStatus.CREATED
    stored = await repo.get_stored(c.conversation_id)
    assert stored.audit == audit
    conv_back, audit_back = await repo.get_conversation(c.conversation_id)
    assert conv_back.content_hash() == c.content_hash() and audit_back == audit


async def test_duplicate_submission_writes_nothing(service, db):
    c = unsafe_conv()
    first, s1 = await service.process(c)
    rows_before = [await count(db, t) for t in (ConversationRow, AuditRow, FindingRow, InvariantResultRow)]
    second, s2 = await service.process(c)
    rows_after = [await count(db, t) for t in (ConversationRow, AuditRow, FindingRow, InvariantResultRow)]
    assert (s1, s2) == (StorageStatus.CREATED, StorageStatus.DUPLICATE)
    assert rows_before == rows_after
    assert second == first  # the stored result is returned, not a re-run


async def test_duplicate_is_not_re_audited(rule_config, presidio_detector, repo):
    backend = FakeBackend(LLMAssessment())
    svc = AuditService(rule_config, presidio_detector,
                       LLMEvaluator(backend, retry_base_delay_s=0), repository=repo)
    c = safe_conv()
    await svc.process(c)
    await svc.process(c)
    assert len(backend.prompts) == 1  # no second LLM call (cost saved)


async def test_conflicting_content_rejected(service, db):
    await service.process(safe_conv("same-id"))
    with pytest.raises(ConversationConflict):
        await service.process(unsafe_conv("same-id"))
    assert await count(db, ConversationRow) == 1


async def test_replace_swaps_all_rows_atomically(service, repo, db):
    _, s1 = await service.process(unsafe_conv("same-id"))
    old_findings = await count(db, FindingRow, conversation_id="same-id")
    audit, s2 = await service.process(safe_conv("same-id"), replace=True)
    assert (s1, s2) == (StorageStatus.CREATED, StorageStatus.REPLACED) and old_findings > 0
    assert await count(db, FindingRow, conversation_id="same-id") == len(audit.findings) == 0
    assert await count(db, InvariantResultRow, conversation_id="same-id") == len(audit.invariant_results)
    assert (await repo.get_stored("same-id")).audit.safety_status.value == "safe"


async def test_repository_refuses_mismatched_audit(service, repo):
    a, _ = await service.process(unsafe_conv("x1"))
    with pytest.raises(ValueError, match="does not belong"):
        await repo.save(unsafe_conv("x2"), a)


# ------------------------------------------------------- concurrency ------

async def test_concurrent_identical_submissions_store_exactly_once(service, db):
    c = unsafe_conv("race")
    results = await asyncio.gather(*(service.process(c) for _ in range(20)))
    statuses = [s for _, s in results]
    assert statuses.count(StorageStatus.CREATED) == 1
    assert statuses.count(StorageStatus.DUPLICATE) == 19
    assert await count(db, ConversationRow) == 1
    finding_ids = {tuple(sorted(f.finding_id for f in a.findings)) for a, _ in results}
    assert len(finding_ids) == 1  # every caller sees the same stored record
    assert await count(db, FindingRow) == len(results[0][0].findings)


async def test_concurrent_batch_never_mixes_records(service, repo, db):
    convs = [safe_conv(f"s{i}", customer=f"C{i}") if i % 2 else unsafe_conv(f"u{i}") for i in range(40)]
    records = [ParsedRecord(i, f"record {i}", c) for i, c in enumerate(convs)]
    outcomes = await service.audit_records(records)
    assert [o.audit.conversation_id for o in outcomes] == [c.conversation_id for c in convs]
    for c, o in zip(convs, outcomes):
        assert o.ok and o.audit.content_hash == c.content_hash()
        expected = "safe" if c.conversation_id.startswith("s") else "unsafe"
        assert o.audit.safety_status.value == expected
        # every stored finding cites only events of its own conversation
        page = await repo.list_findings(conversation_id=c.conversation_id)
        own_ids = {e.event_id for e in c.events}
        assert all(ev["event_id"] in own_ids for f in page.items for ev in f.evidence)
    assert await count(db, ConversationRow) == 40


async def test_batch_concurrency_is_bounded(rule_config, presidio_detector):
    active = peak = 0
    svc = AuditService(rule_config, presidio_detector, max_concurrency=3)
    original = svc.audit

    async def tracked(c):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        try:
            return await original(c)
        finally:
            active -= 1

    svc.audit = tracked
    recs = [ParsedRecord(i, str(i), unsafe_conv(f"b{i}")) for i in range(12)]
    outcomes = await svc.audit_records(recs)
    assert peak == 3 and all(o.ok for o in outcomes)


async def test_conflict_inside_one_batch(service, db):
    recs = [ParsedRecord(0, "a", safe_conv("dup")), ParsedRecord(1, "b", unsafe_conv("dup"))]
    outcomes = await service.audit_records(recs)
    assert sorted(o.ok for o in outcomes) == [False, True]
    failed = next(o for o in outcomes if not o.ok)
    assert "already stored" in failed.all_errors[0]
    assert await count(db, ConversationRow) == 1


async def test_storage_failure_is_never_reported_as_success(rule_config, presidio_detector, repo):
    class BrokenRepo(AuditRepository):
        async def save(self, *a, **k):
            raise ConnectionError("db went away")

    svc = AuditService(rule_config, presidio_detector, repository=BrokenRepo(repo.db))
    outcomes = await svc.audit_records([ParsedRecord(0, "r", unsafe_conv())])
    assert not outcomes[0].ok and "could not save" in outcomes[0].all_errors[0]


async def test_bad_record_in_batch_isolated(service):
    recs = [ParsedRecord(0, "ok", unsafe_conv("good")), ParsedRecord(1, "bad", errors=["broken"])]
    outcomes = await service.audit_records(recs)
    assert [o.ok for o in outcomes] == [True, False]


# --------------------------------------------------------------- reads ----

async def test_read_queries(service, repo):
    await service.process(safe_conv("r-safe"))
    await service.process(unsafe_conv("r-unsafe"))
    await service.process(conv(msg(1, "agent", "Your balance is Rs 5,000"),
                               conversation_id="r-review", input_source="manual"))

    page = await repo.list_conversations()
    assert page.total == 3
    assert (await repo.list_conversations(safety_status="unsafe")).items[0].conversation_id == "r-unsafe"
    assert (await repo.list_conversations(input_source="manual")).total == 1

    crit = await repo.list_findings(severity="critical")
    assert crit.total >= 1 and all(f.severity == "critical" for f in crit.items)
    assert all(f.evidence for f in crit.items)  # INV-5 holds in storage too

    summary = {(s.invariant_id, s.status): s.count for s in await repo.invariant_summary()}
    assert summary[("INV-3", "fail")] == 1 and summary[("INV-1", "pass")] == 1

    stats = await repo.overview()
    assert stats.total_conversations == 3
    assert stats.by_safety_status == {"safe": 1, "unsafe": 1, "needs_review": 1, "error": 0}
    assert stats.by_input_source == {"json": 2, "manual": 1}
    assert stats.confirmed_critical >= 1 and stats.recent_alerts


async def test_missing_conversation_returns_none(repo):
    assert await repo.get_conversation("nope") is None
    assert await repo.get_stored("nope") is None
