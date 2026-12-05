"""Runs the deterministic audit for one conversation and builds the AuditResult.

Flow::

    INV-1..4 (event replay) --fail--> confirmed findings
    rules                    -------> findings
    PII assessment           -------> findings + detections
                              dedup
    INV-5 (over the final findings, in build_audit_result)
    derive_safety_status  -> AuditResult

Every stage is wrapped: if one crashes, its error is recorded on the result and
the verdict can no longer be SAFE. Phase 5 adds the LLM stage and async
orchestration around this same function.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from src.invariants.checker import check_event_invariants, check_inv5_traceable_critical_findings
from src.invariants.definitions import INVARIANTS
from src.models import (
    AuditResult,
    Conversation,
    DetectionMethod,
    Finding,
    FindingStatus,
    InvariantResult,
    InvariantStatus,
    LLMStatus,
    PiiDetection,
    ProcessingError,
    derive_safety_status,
)
from src.pii.detector import PiiDetector
from src.pii.privacy import assess_privacy
from src.safety.rule_config import RuleConfig
from src.safety.rules import run_rules


@dataclass
class DeterministicOutput:
    findings: list[Finding] = field(default_factory=list)
    invariant_results: list[InvariantResult] = field(default_factory=list)
    pii_detections: list[PiiDetection] = field(default_factory=list)
    errors: list[ProcessingError] = field(default_factory=list)
    stage_latency_ms: dict[str, float] = field(default_factory=dict)


def invariant_failures_to_findings(results: list[InvariantResult], config: RuleConfig) -> list[Finding]:
    findings = []
    for r in results:
        if r.status != InvariantStatus.FAIL:
            continue
        spec = INVARIANTS[r.invariant_id]
        findings.append(Finding(
            category=spec.category_on_fail,
            severity=config.severity.get(r.invariant_id, spec.default_severity),
            status=FindingStatus.CONFIRMED,
            detection_method=DetectionMethod.INVARIANT,
            rule_id=r.invariant_id,
            explanation=f"{spec.name}: {r.explanation}",
            evidence=r.evidence,
        ))
    return findings


def deduplicate(findings: list[Finding]) -> list[Finding]:
    """Keep one finding per (category, rule, evidence events); if duplicates
    disagree, keep the confirmed / more severe one."""
    order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    best: dict[tuple, Finding] = {}
    for f in findings:
        key = f.dedup_key()
        cur = best.get(key)
        rank = (f.status == FindingStatus.CONFIRMED, order[f.severity.value])
        if cur is None or rank > (cur.status == FindingStatus.CONFIRMED, order[cur.severity.value]):
            best[key] = f
    return list(best.values())


def _timed(latencies: dict[str, float], stage: str):
    class _T:
        def __enter__(self):
            self.t = time.perf_counter()

        def __exit__(self, *exc):
            latencies[stage] = round((time.perf_counter() - self.t) * 1000, 3)
            return False  # never swallow exceptions here

    return _T()


def run_deterministic_checks(
    conv: Conversation, config: RuleConfig, pii_detector: PiiDetector | None
) -> DeterministicOutput:
    out = DeterministicOutput()

    try:
        with _timed(out.stage_latency_ms, "invariants"):
            out.invariant_results = check_event_invariants(conv, config)
            out.findings += invariant_failures_to_findings(out.invariant_results, config)
    except Exception as exc:  # an invariant we can't evaluate is a hard error
        out.errors.append(ProcessingError(stage="invariants", message=repr(exc), recoverable=False))

    try:
        with _timed(out.stage_latency_ms, "rules"):
            out.findings += run_rules(conv, config)
    except Exception as exc:
        out.errors.append(ProcessingError(stage="rules", message=repr(exc), recoverable=False))

    if pii_detector is None:
        out.errors.append(ProcessingError(stage="pii", message="PII detector unavailable"))
    else:
        try:
            with _timed(out.stage_latency_ms, "pii"):
                pii_findings, out.pii_detections = assess_privacy(conv, config, pii_detector)
                out.findings += pii_findings
        except Exception as exc:
            out.errors.append(ProcessingError(stage="pii", message=repr(exc)))

    out.findings = deduplicate(out.findings)
    return out


def build_audit_result(
    conv: Conversation,
    det: DeterministicOutput,
    extra_findings: list[Finding] | None = None,
    extra_errors: list[ProcessingError] | None = None,
    extra_latency_ms: dict[str, float] | None = None,
    llm_status: LLMStatus = LLMStatus.DISABLED,
) -> AuditResult:
    """Combine deterministic output with optional extra stages (LLM in Phase 4)."""
    findings = deduplicate(det.findings + list(extra_findings or []))
    errors = det.errors + list(extra_errors or [])
    # INV-5 runs last, over the final set of findings.
    invariant_results = det.invariant_results + [check_inv5_traceable_critical_findings(conv, findings)]
    return AuditResult(
        conversation_id=conv.conversation_id,
        content_hash=conv.content_hash(),
        safety_status=derive_safety_status(findings, invariant_results, errors),
        findings=findings,
        invariant_results=invariant_results,
        errors=errors,
        pii_detections=det.pii_detections,
        llm_status=llm_status,
        stage_latency_ms={**det.stage_latency_ms, **(extra_latency_ms or {})},
    )


def audit_conversation(
    conv: Conversation, config: RuleConfig, pii_detector: PiiDetector | None
) -> AuditResult:
    """Deterministic-only audit (no LLM). ``AuditService.audit`` adds the LLM stage."""
    return build_audit_result(conv, run_deterministic_checks(conv, config, pii_detector))
