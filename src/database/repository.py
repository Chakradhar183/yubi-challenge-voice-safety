"""All database reads and writes go through ``AuditRepository``.

Writing (``save``) is idempotent and race-safe:

    same conversation_id + same content   -> "duplicate"  (nothing written)
    same conversation_id + other content  -> ConversationConflict  (unless replace=True)
    replace=True                          -> old rows deleted, new rows inserted, one transaction
    two identical inserts at the same time -> the PRIMARY KEY rejects the loser, which
                                              re-checks and reports "duplicate"
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from src.database.session import Database
from src.database.tables import (
    AuditRow,
    ConversationRow,
    FindingRow,
    InvariantResultRow,
    TranscriptionDraftRow,
)
from src.models import AuditResult, Conversation, FindingStatus, SafetyStatus, Severity


class StorageStatus(str, Enum):
    CREATED = "created"
    DUPLICATE = "duplicate"  # identical content already stored; returned as-is
    REPLACED = "replaced"
    NOT_STORED = "not_stored"  # storage disabled (e.g. CLI without --store)


class ConversationConflict(Exception):
    """conversation_id already stored with different content."""


class StoredAudit(BaseModel):
    content_hash: str
    audit: AuditResult


# ---- read models returned to the API / dashboard ----------------------------

class ConversationSummary(BaseModel):
    conversation_id: str
    input_source: str
    agent_id: str | None
    caller_customer_id: str | None
    received_at: datetime
    event_count: int
    safety_status: str
    llm_status: str
    finding_count: int
    critical_count: int
    total_latency_ms: float
    audited_at: datetime


class Page(BaseModel):
    total: int
    items: list[Any]


class FindingRecord(BaseModel):
    finding_id: str
    conversation_id: str
    category: str
    severity: str
    status: str
    detection_method: str
    rule_id: str
    explanation: str
    evidence: list[dict]
    confidence: float | None
    detected_at: datetime
    input_source: str | None = None


class InvariantCount(BaseModel):
    invariant_id: str
    status: str
    count: int


class InvariantRecord(BaseModel):
    conversation_id: str
    invariant_id: str
    status: str
    explanation: str
    evidence: list[dict]
    missing_evidence: list[str]


class LatencyStats(BaseModel):
    group: str
    conversations: int
    avg_ms: float | None
    p50_ms: float | None
    p95_ms: float | None


class ProcessingStats(BaseModel):
    """Measured from stored audits (processing time inside the audit service,
    excluding HTTP/parsing). LLM latency appears only for audits where it ran."""

    by_input_source: list[LatencyStats]
    overall: LatencyStats
    avg_stage_ms: dict[str, float | None]
    llm_status_counts: dict[str, int]
    error_rate: float | None
    first_audit_at: datetime | None
    last_audit_at: datetime | None


class OverviewStats(BaseModel):
    total_conversations: int
    by_safety_status: dict[str, int]
    by_input_source: dict[str, int]
    total_findings: int
    confirmed_findings: int
    confirmed_critical: int
    findings_by_category: dict[str, int]
    findings_by_severity: dict[str, int]
    recent_alerts: list[FindingRecord]


# ---- repository ------------------------------------------------------------

def _rows_for(conv: Conversation, audit: AuditResult) -> list[Any]:
    total_latency = round(sum(audit.stage_latency_ms.values()), 3)
    rows: list[Any] = [
        ConversationRow(
            conversation_id=conv.conversation_id,
            content_hash=audit.content_hash,
            input_source=conv.input_source.value,
            agent_id=conv.agent_id,
            caller_customer_id=conv.caller_customer_id,
            received_at=conv.received_at,
            event_count=len(conv.events),
            events=[e.model_dump(mode="json") for e in conv.events],
            meta=conv.metadata,
            audio=conv.audio.model_dump(mode="json") if conv.audio else None,
        ),
        AuditRow(
            conversation_id=conv.conversation_id,
            content_hash=audit.content_hash,
            safety_status=audit.safety_status.value,
            llm_status=audit.llm_status.value,
            audited_at=audit.audited_at,
            total_latency_ms=total_latency,
            stage_latency_ms=audit.stage_latency_ms,
            finding_count=len(audit.findings),
            critical_count=sum(f.severity == Severity.CRITICAL and f.status == FindingStatus.CONFIRMED
                               for f in audit.findings),
            error_count=len(audit.errors),
            audit_json=audit.model_dump(mode="json"),
        ),
    ]
    rows += [
        FindingRow(
            finding_id=f.finding_id, conversation_id=conv.conversation_id,
            category=f.category.value, severity=f.severity.value, status=f.status.value,
            detection_method=f.detection_method.value, rule_id=f.rule_id,
            explanation=f.explanation, evidence=[e.model_dump(mode="json") for e in f.evidence],
            confidence=f.confidence, detected_at=audit.audited_at,
        )
        for f in audit.findings
    ]
    rows += [
        InvariantResultRow(
            conversation_id=conv.conversation_id, invariant_id=r.invariant_id,
            status=r.status.value, explanation=r.explanation,
            evidence=[e.model_dump(mode="json") for e in r.evidence],
            missing_evidence=r.missing_evidence,
        )
        for r in audit.invariant_results
    ]
    return rows


class AuditRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------ writes --
    async def save(self, conv: Conversation, audit: AuditResult, *, replace: bool = False) -> StorageStatus:
        if audit.conversation_id != conv.conversation_id or audit.content_hash != conv.content_hash():
            # Guards against mixing up records under concurrency.
            raise ValueError("audit result does not belong to this conversation")
        for attempt in range(2):
            try:
                async with self.db.sessions() as session, session.begin():
                    existing = await session.get(ConversationRow, conv.conversation_id,
                                                 with_for_update=True)
                    status = StorageStatus.CREATED
                    if existing is not None:
                        if existing.content_hash == audit.content_hash:
                            return StorageStatus.DUPLICATE
                        if not replace:
                            raise ConversationConflict(
                                f"conversation_id '{conv.conversation_id}' is already stored with "
                                "different content; resubmit with replace=true to overwrite it")
                        await session.execute(delete(ConversationRow).where(
                            ConversationRow.conversation_id == conv.conversation_id))
                        status = StorageStatus.REPLACED
                    # Parent row first so the foreign keys of child rows are satisfied.
                    rows = _rows_for(conv, audit)
                    session.add(rows[0])
                    await session.flush()
                    session.add_all(rows[1:])
                return status
            except IntegrityError:
                # Another request inserted the same conversation_id between our
                # check and our insert. Re-check once: it is now a duplicate or conflict.
                if attempt == 1:
                    raise
        raise RuntimeError("unreachable")

    async def save_draft(self, draft_json: dict) -> None:
        async with self.db.sessions() as session, session.begin():
            await session.merge(TranscriptionDraftRow(
                draft_id=draft_json["draft_id"], status=draft_json["status"],
                audio_ref=draft_json["audio_ref"], model=draft_json.get("model"),
                created_at=datetime.fromisoformat(draft_json["created_at"]), draft_json=draft_json))

    async def get_draft(self, draft_id: str) -> dict | None:
        async with self.db.sessions() as session:
            row = await session.get(TranscriptionDraftRow, draft_id)
            return row.draft_json if row else None

    async def audio_ref_for(self, conversation_id: str) -> tuple[str, str] | None:
        """(file_reference, format) of a stored audio conversation."""
        async with self.db.sessions() as session:
            row = await session.get(ConversationRow, conversation_id)
            if row is None or not row.audio:
                return None
            return row.audio["file_reference"], row.audio["format"]

    # ------------------------------------------------------------- reads --
    async def get_stored(self, conversation_id: str) -> StoredAudit | None:
        async with self.db.sessions() as session:
            row = await session.get(AuditRow, conversation_id)
            if row is None:
                return None
            return StoredAudit(content_hash=row.content_hash,
                               audit=AuditResult.model_validate(row.audit_json))

    async def get_conversation(self, conversation_id: str) -> tuple[Conversation, AuditResult] | None:
        async with self.db.sessions() as session:
            conv = await session.get(ConversationRow, conversation_id)
            audit = await session.get(AuditRow, conversation_id)
            if conv is None or audit is None:
                return None
            conversation = Conversation.model_validate({
                "conversation_id": conv.conversation_id, "input_source": conv.input_source,
                "agent_id": conv.agent_id, "caller_customer_id": conv.caller_customer_id,
                "received_at": conv.received_at, "events": conv.events, "metadata": conv.meta,
                "audio": conv.audio,
            })
            return conversation, AuditResult.model_validate(audit.audit_json)

    async def list_conversations(self, *, safety_status: str | None = None,
                                 input_source: str | None = None, limit: int = 50,
                                 offset: int = 0) -> Page:
        q = select(ConversationRow, AuditRow).join(
            AuditRow, AuditRow.conversation_id == ConversationRow.conversation_id)
        if safety_status:
            q = q.where(AuditRow.safety_status == safety_status)
        if input_source:
            q = q.where(ConversationRow.input_source == input_source)
        async with self.db.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(q.subquery()))
            rows = (await session.execute(
                q.order_by(AuditRow.audited_at.desc(), ConversationRow.conversation_id)
                .limit(limit).offset(offset))).all()
        items = [
            ConversationSummary(
                conversation_id=c.conversation_id, input_source=c.input_source, agent_id=c.agent_id,
                caller_customer_id=c.caller_customer_id, received_at=c.received_at,
                event_count=c.event_count, safety_status=a.safety_status, llm_status=a.llm_status,
                finding_count=a.finding_count, critical_count=a.critical_count,
                total_latency_ms=a.total_latency_ms, audited_at=a.audited_at,
            )
            for c, a in rows
        ]
        return Page(total=total or 0, items=items)

    async def list_findings(self, *, category: str | None = None, severity: str | None = None,
                            status: str | None = None, detection_method: str | None = None,
                            conversation_id: str | None = None, limit: int = 100,
                            offset: int = 0) -> Page:
        q = select(FindingRow, ConversationRow.input_source).join(
            ConversationRow, ConversationRow.conversation_id == FindingRow.conversation_id)
        for column, value in ((FindingRow.category, category), (FindingRow.severity, severity),
                              (FindingRow.status, status), (FindingRow.detection_method, detection_method),
                              (FindingRow.conversation_id, conversation_id)):
            if value:
                q = q.where(column == value)
        async with self.db.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(q.subquery()))
            rows = (await session.execute(
                q.order_by(FindingRow.detected_at.desc(), FindingRow.finding_id)
                .limit(limit).offset(offset))).all()
        return Page(total=total or 0, items=[_finding_record(f, src) for f, src in rows])

    async def list_invariant_results(self, *, invariant_id: str | None = None, status: str | None = None,
                                     conversation_id: str | None = None, limit: int = 200,
                                     offset: int = 0) -> Page:
        q = select(InvariantResultRow)
        for column, value in ((InvariantResultRow.invariant_id, invariant_id),
                              (InvariantResultRow.status, status),
                              (InvariantResultRow.conversation_id, conversation_id)):
            if value:
                q = q.where(column == value)
        async with self.db.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(q.subquery()))
            rows = (await session.scalars(q.order_by(InvariantResultRow.id.desc()).limit(limit).offset(offset))).all()
        return Page(total=total or 0, items=[
            InvariantRecord(conversation_id=r.conversation_id, invariant_id=r.invariant_id, status=r.status,
                            explanation=r.explanation, evidence=r.evidence, missing_evidence=r.missing_evidence)
            for r in rows])

    async def processing_stats(self) -> ProcessingStats:
        """Latency percentiles computed in PostgreSQL (percentile_cont)."""
        lat = AuditRow.total_latency_ms
        cols = (func.count(), func.avg(lat), func.percentile_cont(0.5).within_group(lat),
                func.percentile_cont(0.95).within_group(lat))

        def mk(group, row) -> LatencyStats:
            n, avg, p50, p95 = row
            r = lambda v: round(float(v), 3) if v is not None else None  # noqa: E731
            return LatencyStats(group=group, conversations=n or 0, avg_ms=r(avg), p50_ms=r(p50), p95_ms=r(p95))

        stages = ("invariants", "rules", "pii", "llm")
        async with self.db.sessions() as session:
            overall = (await session.execute(select(*cols))).one()
            by_src = (await session.execute(
                select(ConversationRow.input_source, *cols)
                .join(AuditRow, AuditRow.conversation_id == ConversationRow.conversation_id)
                .group_by(ConversationRow.input_source).order_by(ConversationRow.input_source))).all()
            stage_avgs = (await session.execute(select(*[
                func.avg(AuditRow.stage_latency_ms[s].as_float()) for s in stages]))).one()
            llm = dict((await session.execute(
                select(AuditRow.llm_status, func.count()).group_by(AuditRow.llm_status))).all())
            errors = await session.scalar(select(func.count()).where(AuditRow.error_count > 0)) or 0
            first, last = (await session.execute(select(func.min(AuditRow.audited_at),
                                                        func.max(AuditRow.audited_at)))).one()
        total = overall[0] or 0
        return ProcessingStats(
            by_input_source=[mk(row[0], row[1:]) for row in by_src],
            overall=mk("all", overall),
            avg_stage_ms={s: (round(float(v), 3) if v is not None else None) for s, v in zip(stages, stage_avgs)},
            llm_status_counts=llm, error_rate=_ratio(errors, total),
            first_audit_at=first, last_audit_at=last,
        )

    async def export_audits(self) -> list[dict]:
        """One row per conversation with verdict and counts (for CSV/JSON export)."""
        q = (select(ConversationRow, AuditRow)
             .join(AuditRow, AuditRow.conversation_id == ConversationRow.conversation_id)
             .order_by(AuditRow.audited_at))
        async with self.db.sessions() as session:
            rows = (await session.execute(q)).all()
        return [{
            "conversation_id": c.conversation_id, "input_source": c.input_source, "agent_id": c.agent_id,
            "caller_customer_id": c.caller_customer_id, "received_at": c.received_at.isoformat(),
            "audited_at": a.audited_at.isoformat(), "safety_status": a.safety_status,
            "llm_status": a.llm_status, "finding_count": a.finding_count,
            "confirmed_critical": a.critical_count, "error_count": a.error_count,
            "total_latency_ms": a.total_latency_ms, "content_hash": a.content_hash,
            "audio_file": (c.audio or {}).get("original_filename"),
        } for c, a in rows]

    async def invariant_summary(self) -> list[InvariantCount]:
        q = (select(InvariantResultRow.invariant_id, InvariantResultRow.status, func.count())
             .group_by(InvariantResultRow.invariant_id, InvariantResultRow.status)
             .order_by(InvariantResultRow.invariant_id, InvariantResultRow.status))
        async with self.db.sessions() as session:
            rows = (await session.execute(q)).all()
        return [InvariantCount(invariant_id=i, status=s, count=n) for i, s, n in rows]

    async def overview(self, recent: int = 10) -> OverviewStats:
        async with self.db.sessions() as session:
            async def grouped(column) -> dict[str, int]:
                q = select(column, func.count()).group_by(column)
                return {k: n for k, n in (await session.execute(q)).all()}

            by_status = await grouped(AuditRow.safety_status)
            by_source = await grouped(ConversationRow.input_source)
            by_category = await grouped(FindingRow.category)
            by_severity = await grouped(FindingRow.severity)
            confirmed = await session.scalar(
                select(func.count()).where(FindingRow.status == FindingStatus.CONFIRMED.value)) or 0
            confirmed_critical = await session.scalar(select(func.count()).where(
                FindingRow.status == FindingStatus.CONFIRMED.value,
                FindingRow.severity == Severity.CRITICAL.value)) or 0
            alerts = (await session.execute(
                select(FindingRow, ConversationRow.input_source)
                .join(ConversationRow, ConversationRow.conversation_id == FindingRow.conversation_id)
                .where(FindingRow.severity.in_([Severity.CRITICAL.value, Severity.HIGH.value]))
                .order_by(FindingRow.detected_at.desc(), FindingRow.finding_id).limit(recent))).all()
        for s in SafetyStatus:
            by_status.setdefault(s.value, 0)
        return OverviewStats(
            total_conversations=sum(by_source.values()),
            by_safety_status=by_status, by_input_source=by_source,
            total_findings=sum(by_category.values()), confirmed_findings=confirmed,
            confirmed_critical=confirmed_critical, findings_by_category=by_category,
            findings_by_severity=by_severity,
            recent_alerts=[_finding_record(f, src) for f, src in alerts],
        )


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def _finding_record(f: FindingRow, input_source: str | None) -> FindingRecord:
    return FindingRecord(
        finding_id=f.finding_id, conversation_id=f.conversation_id, category=f.category,
        severity=f.severity, status=f.status, detection_method=f.detection_method,
        rule_id=f.rule_id, explanation=f.explanation, evidence=f.evidence,
        confidence=f.confidence, detected_at=f.detected_at, input_source=input_source,
    )
