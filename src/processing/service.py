"""AuditService: the single entry point the API and CLI use to audit conversations.

For one conversation, two independent stages run at the same time::

    asyncio.gather(
        deterministic checks  (invariants + rules + PII, in a worker thread),
        LLM evaluation        (network call, if enabled),
    )  ->  build_audit_result(...)

A failure in either stage is recorded as an error on the result, so it can
never turn into a SAFE verdict.

With a repository, ``process`` also stores the result (see
src/database/repository.py for the duplicate / conflict rules) and skips
re-auditing content that is already stored. Batches run concurrently, at most
``max_concurrency`` conversations at a time; one record's failure stays in
that record.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from src.database.repository import AuditRepository, ConversationConflict, StorageStatus
from src.ingestion.common import ParsedRecord
from src.llm.evaluator import LLMEvaluator, LLMStageResult
from src.models import AuditResult, Conversation, LLMStatus, ProcessingError, SafetyStatus
from src.pii.detector import PiiDetector
from src.safety.engine import DeterministicOutput, build_audit_result, run_deterministic_checks
from src.safety.rule_config import RuleConfig

log = logging.getLogger(__name__)


class StorageFailed(Exception):
    """The audit ran but could not be saved - reported, never shown as success."""


@dataclass
class RecordOutcome:
    """Result for one record of a batch: audited (and stored), or failed with errors."""

    record: ParsedRecord
    audit: AuditResult | None = None
    storage: StorageStatus | None = None
    errors: list[str] | None = None

    @property
    def ok(self) -> bool:
        return self.audit is not None and not self.errors

    @property
    def all_errors(self) -> list[str]:
        return list(self.record.errors) + list(self.errors or [])


class AuditService:
    def __init__(self, config: RuleConfig, pii_detector: PiiDetector | None,
                 llm_evaluator: LLMEvaluator | None = None,
                 repository: AuditRepository | None = None, max_concurrency: int = 10) -> None:
        self.config = config
        self.pii_detector = pii_detector
        self.llm_evaluator = llm_evaluator
        self.repository = repository
        self.max_concurrency = max_concurrency
        if pii_detector is None:
            log.warning("PII detector unavailable: every audit will need human review")
        if llm_evaluator is None:
            log.info("LLM evaluation disabled: deterministic checks only")

    @property
    def llm_backend_name(self) -> str | None:
        return self.llm_evaluator.backend.name if self.llm_evaluator else None

    async def _llm_stage(self, conv: Conversation) -> LLMStageResult:
        if self.llm_evaluator is None:
            return LLMStageResult(status=LLMStatus.DISABLED)
        try:
            return await self.llm_evaluator.evaluate(conv, self.pii_detector)
        except Exception as exc:  # defensive: evaluate() should not raise
            log.exception("LLM stage crashed")
            return LLMStageResult(status=LLMStatus.FAILED,
                                  errors=[ProcessingError(stage="llm", message=f"crashed: {exc!r}")])

    async def audit(self, conv: Conversation) -> AuditResult:
        det_result, llm = await asyncio.gather(
            asyncio.to_thread(run_deterministic_checks, conv, self.config, self.pii_detector),
            self._llm_stage(conv),
            return_exceptions=True,
        )
        if isinstance(det_result, BaseException):  # should not happen; stages catch their own errors
            det_result = DeterministicOutput(errors=[ProcessingError(
                stage="deterministic", message=f"crashed: {det_result!r}", recoverable=False)])
        if isinstance(llm, BaseException):
            llm = LLMStageResult(status=LLMStatus.FAILED,
                                 errors=[ProcessingError(stage="llm", message=f"crashed: {llm!r}")])
        latency = {"llm": llm.latency_ms} if llm.status != LLMStatus.DISABLED else {}
        return build_audit_result(conv, det_result, extra_findings=llm.findings,
                                  extra_errors=llm.errors, extra_latency_ms=latency,
                                  llm_status=llm.status)

    async def process(self, conv: Conversation, *, replace: bool = False) -> tuple[AuditResult, StorageStatus]:
        """Audit one conversation and store it (if a repository is configured).

        Raises ConversationConflict or StorageFailed; never returns an unsaved
        result as if it were saved.
        """
        if self.repository is None:
            return await self.audit(conv), StorageStatus.NOT_STORED
        try:
            stored = await self.repository.get_stored(conv.conversation_id)
        except Exception as exc:
            raise StorageFailed(f"could not read database: {exc!r}") from exc
        if stored is not None:
            if stored.content_hash == conv.content_hash():
                return stored.audit, StorageStatus.DUPLICATE  # no re-audit, no new rows
            if not replace:
                raise ConversationConflict(
                    f"conversation_id '{conv.conversation_id}' is already stored with different "
                    "content; resubmit with replace=true to overwrite it")

        audit = await self.audit(conv)
        try:
            status = await self.repository.save(conv, audit, replace=replace)
        except ConversationConflict:
            raise
        except Exception as exc:
            raise StorageFailed(f"could not save audit: {exc!r}") from exc
        if status == StorageStatus.DUPLICATE:
            # A concurrent request stored identical content first; return that
            # record so every caller sees the same stored result.
            stored = await self.repository.get_stored(conv.conversation_id)
            if stored is not None:
                audit = stored.audit
        return audit, status

    async def audit_records(self, records: list[ParsedRecord], *, replace: bool = False) -> list[RecordOutcome]:
        """Process a batch concurrently; output order matches input order."""
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def one(record: ParsedRecord) -> RecordOutcome:
            if record.conversation is None:
                return RecordOutcome(record)
            async with semaphore:
                try:
                    audit, storage = await self.process(record.conversation, replace=replace)
                except (ConversationConflict, StorageFailed) as exc:
                    return RecordOutcome(record, errors=[str(exc)])
                except Exception as exc:  # unexpected: isolate to this record
                    log.exception("processing failed for %s", record.label)
                    return RecordOutcome(record, errors=[f"processing failed: {exc!r}"])
            return RecordOutcome(record, audit=audit, storage=storage)

        return list(await asyncio.gather(*(one(r) for r in records)))


def summarize(outcomes: list[RecordOutcome]) -> dict[str, int]:
    summary = {"total": len(outcomes), "rejected": sum(not o.ok for o in outcomes)}
    for status in StorageStatus:
        n = sum(o.storage == status for o in outcomes)
        if n:
            summary[f"stored_{status.value}"] = n
    for status in SafetyStatus:
        summary[status.value] = sum(o.ok and o.audit.safety_status == status for o in outcomes)
    return summary
