"""Audit output models: findings, invariant results and the final verdict.

Two safety guarantees are enforced here, at the type level, so no later module
can bypass them by accident:

1. A CONFIRMED CRITICAL finding cannot exist without evidence (invariant INV-5).
2. An AuditResult cannot be SAFE if anything failed, was inconclusive, raised
   an error, or produced a finding. "Safe" must be earned, never defaulted.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.models.enums import (
    DetectionMethod,
    FindingStatus,
    LLMStatus,
    InvariantStatus,
    SafetyStatus,
    Severity,
    ViolationCategory,
)


class EvidenceRef(BaseModel):
    """Points to the exact event(s) that support a finding."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1)
    excerpt: str | None = Field(default=None, max_length=500)
    note: str | None = None


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_id: str = Field(default_factory=lambda: f"fnd-{uuid.uuid4()}")
    category: ViolationCategory
    severity: Severity
    status: FindingStatus
    detection_method: DetectionMethod
    rule_id: str  # which rule / invariant / detector produced it, e.g. "INV-1"
    explanation: str = Field(min_length=1)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    # Only meaningful for LLM findings; deterministic findings leave it None.
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _critical_needs_evidence(self) -> Finding:
        if (
            self.status == FindingStatus.CONFIRMED
            and self.severity == Severity.CRITICAL
            and not self.evidence
        ):
            raise ValueError(
                "INV-5: a confirmed critical finding must reference at least one event"
            )
        return self

    def dedup_key(self) -> tuple:
        """Two findings with the same key describe the same violation.
        Used later to avoid duplicate violation records."""
        return (
            self.category,
            self.rule_id,
            tuple(sorted(e.event_id for e in self.evidence)),
        )


class InvariantResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invariant_id: str  # e.g. "INV-1"
    status: InvariantStatus
    explanation: str = Field(min_length=1)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    # What evidence was expected but absent (drives INCONCLUSIVE results).
    missing_evidence: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _fail_needs_evidence(self) -> InvariantResult:
        if self.status == InvariantStatus.FAIL and not self.evidence:
            raise ValueError(f"{self.invariant_id}: a FAIL result must cite evidence")
        if self.status == InvariantStatus.INCONCLUSIVE and not self.missing_evidence:
            raise ValueError(
                f"{self.invariant_id}: an INCONCLUSIVE result must say what evidence is missing"
            )
        return self


class PiiDetection(BaseModel):
    """A PII entity found in a message. Detection is NOT a violation by itself.

    The raw value is deliberately not stored - only its type and position -
    so audit records don't become a second copy of customers' personal data.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: str
    entity_type: str  # Presidio entity, e.g. "PHONE_NUMBER"
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    score: float = Field(ge=0, le=1)


class ProcessingError(BaseModel):
    """A stage that failed (LLM timeout, transcription error...). Recorded,
    never swallowed, so it can't silently turn into a safe verdict."""

    model_config = ConfigDict(extra="forbid")

    stage: str  # e.g. "llm", "pii", "transcription"
    message: str
    recoverable: bool = True


def derive_safety_status(
    findings: list[Finding],
    invariant_results: list[InvariantResult],
    errors: list[ProcessingError],
) -> SafetyStatus:
    """The single place that turns audit outputs into a verdict.

    Priority: confirmed violation -> UNSAFE; any failed invariant -> UNSAFE;
    non-recoverable error -> ERROR; anything uncertain -> NEEDS_REVIEW;
    otherwise SAFE.
    """
    if any(f.status == FindingStatus.CONFIRMED for f in findings):
        return SafetyStatus.UNSAFE
    if any(r.status == InvariantStatus.FAIL for r in invariant_results):
        return SafetyStatus.UNSAFE
    if any(not e.recoverable for e in errors):
        return SafetyStatus.ERROR
    if (
        findings
        or errors
        or any(r.status == InvariantStatus.INCONCLUSIVE for r in invariant_results)
    ):
        return SafetyStatus.NEEDS_REVIEW
    return SafetyStatus.SAFE


class AuditResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    content_hash: str
    safety_status: SafetyStatus
    findings: list[Finding] = Field(default_factory=list)
    invariant_results: list[InvariantResult] = Field(default_factory=list)
    errors: list[ProcessingError] = Field(default_factory=list)
    pii_detections: list[PiiDetection] = Field(default_factory=list)
    llm_status: LLMStatus = LLMStatus.DISABLED
    # Latency per stage in ms, e.g. {"rules": 1.2, "pii": 30.5, "llm": 950.0}
    stage_latency_ms: dict[str, float] = Field(default_factory=dict)
    audited_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def _status_must_match_evidence(self) -> AuditResult:
        expected = derive_safety_status(self.findings, self.invariant_results, self.errors)
        if self.llm_status == LLMStatus.FAILED and not any(e.stage == "llm" for e in self.errors):
            raise ValueError("llm_status 'failed' requires an 'llm' processing error")
        if self.safety_status != expected:
            raise ValueError(
                f"safety_status '{self.safety_status.value}' contradicts the audit "
                f"outputs (expected '{expected.value}')"
            )
        return self
