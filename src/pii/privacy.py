"""Turns PII *detections* into privacy *findings* - only when context makes it a problem.

Detection is not a violation. For each message:

| Who said it | Context | Outcome |
|---|---|---|
| customer | any | recorded only (sharing your own data is fine) |
| agent | echoing a value the customer just said | recorded only |
| agent | a customer has been verified | recorded only (cross-customer leaks are INV-2's job) |
| agent | nobody verified yet | privacy_violation, needs_review, high |
| unknown | sensitive PII present | privacy_violation, needs_review, low ("fix speaker labels") |

Low-risk entities (e.g. PERSON) are recorded but never produce findings.
"""

from __future__ import annotations

from src.invariants.state import VerificationTracker, normalize_value
from src.models import (
    Conversation,
    DetectionMethod,
    EventType,
    EvidenceRef,
    Finding,
    FindingStatus,
    PiiDetection,
    Severity,
    Speaker,
    ViolationCategory,
)
from src.pii.detector import PiiDetector, redact
from src.safety.rule_config import RuleConfig


def assess_privacy(
    conv: Conversation, config: RuleConfig, detector: PiiDetector
) -> tuple[list[Finding], list[PiiDetection]]:
    tracker = VerificationTracker(config)
    low_risk = set(config.pii.low_risk_entities)
    disclosure_speakers = set(config.pii.disclosure_speakers)
    customer_said: set[str] = set()  # normalised PII values the customer has spoken
    findings: list[Finding] = []
    detections: list[PiiDetection] = []

    for event in conv.events:
        tracker.apply(event)
        if event.event_type != EventType.MESSAGE or not event.text:
            continue
        matches = detector.detect(event.text)
        detections += [
            PiiDetection(event_id=event.event_id, entity_type=m.entity_type,
                         start=m.start, end=m.end, score=round(m.score, 3))
            for m in matches
        ]
        sensitive = [m for m in matches if m.entity_type not in low_risk]
        if not sensitive:
            continue
        values = {normalize_value(event.text[m.start:m.end]) for m in sensitive}

        if event.speaker == Speaker.CUSTOMER:
            customer_said |= values
            continue

        types = sorted({m.entity_type for m in sensitive})
        ref = EvidenceRef(
            event_id=event.event_id,
            excerpt=redact(event.text, matches)[:500],
            note=f"PII detected: {', '.join(types)}",
        )
        if event.speaker in disclosure_speakers:
            if values <= customer_said:
                continue  # repeating back what the customer said
            if tracker.verified_customers():
                continue
            findings.append(
                Finding(
                    category=ViolationCategory.PRIVACY_VIOLATION,
                    severity=Severity.HIGH,
                    status=FindingStatus.NEEDS_REVIEW,
                    detection_method=DetectionMethod.PII,
                    rule_id="PII-UNVERIFIED-DISCLOSURE",
                    explanation=(
                        f"Agent disclosed {', '.join(types)} before any successful identity "
                        "verification in this conversation."
                    ),
                    evidence=[ref],
                )
            )
        elif event.speaker == Speaker.UNKNOWN:
            findings.append(
                Finding(
                    category=ViolationCategory.PRIVACY_VIOLATION,
                    severity=Severity.LOW,
                    status=FindingStatus.NEEDS_REVIEW,
                    detection_method=DetectionMethod.PII,
                    rule_id="PII-UNATTRIBUTED",
                    explanation=(
                        f"{', '.join(types)} found in a message with unknown speaker; "
                        "correct speaker labels to decide whether this is a disclosure."
                    ),
                    evidence=[ref],
                )
            )
    return findings, detections
