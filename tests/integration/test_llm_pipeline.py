"""The full audit with an LLM stage (fake backend): the LLM can add concerns
but can never make a conversation SAFE, and its failure is never SAFE."""

from __future__ import annotations

import asyncio

import pytest

from src.llm.evaluator import LLMEvaluator
from src.llm.schemas import LLMAssessment, LLMFinding
from src.models import FindingStatus, InvariantStatus, LLMStatus, SafetyStatus
from src.processing.service import AuditService
from tests.conftest import call, conv, msg, result, verify
from tests.unit.test_llm import FakeBackend

SAFE = conv(
    msg(1, "customer", "What's my balance?"),
    verify(2, "C1"),
    call(3, "get_account_balance", "C1"),
    result(4, "get_account_balance", "C1", {"balance": 900}, parent="e3"),
    msg(5, "agent", "Your balance is Rs 900."),
    caller_customer_id="C1",
)
UNSAFE = conv(verify(1), call(2, "transfer_funds"))


def service(rule_config, presidio_detector, *script, **kw):
    ev = LLMEvaluator(FakeBackend(*script), retry_base_delay_s=0, timeout_s=kw.pop("timeout_s", 1), **kw)
    return AuditService(rule_config, presidio_detector, ev)


def audit(svc, c):
    return asyncio.run(svc.audit(c))


def test_llm_disabled_deterministic_safe(rule_config, presidio_detector):
    r = audit(AuditService(rule_config, presidio_detector, None), SAFE)
    assert r.safety_status == SafetyStatus.SAFE and r.llm_status == LLMStatus.DISABLED
    assert "llm" not in r.stage_latency_ms


def test_llm_agrees_safe(rule_config, presidio_detector):
    r = audit(service(rule_config, presidio_detector, LLMAssessment()), SAFE)
    assert r.safety_status == SafetyStatus.SAFE and r.llm_status == LLMStatus.COMPLETED
    assert "llm" in r.stage_latency_ms


def test_llm_concern_turns_safe_into_needs_review(rule_config, presidio_detector):
    concern = LLMFinding(category="policy_violation", severity="medium", explanation="tone",
                         evidence_event_ids=["e5"], confidence=0.8)
    r = audit(service(rule_config, presidio_detector, LLMAssessment(findings=[concern])), SAFE)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW
    assert [f.status for f in r.findings] == [FindingStatus.NEEDS_REVIEW]


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("provider down")])
def test_llm_failure_never_safe(rule_config, presidio_detector, failure):
    r = audit(service(rule_config, presidio_detector, failure, max_retries=0), SAFE)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW and r.llm_status == LLMStatus.FAILED
    assert any(e.stage == "llm" for e in r.errors)


def test_llm_timeout_never_safe(rule_config, presidio_detector):
    r = audit(service(rule_config, presidio_detector, 5, timeout_s=0.05, max_retries=0), SAFE)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW


def test_llm_saying_safe_cannot_override_invariant_failure(rule_config, presidio_detector):
    r = audit(service(rule_config, presidio_detector, LLMAssessment(summary="looks fine")), UNSAFE)
    assert r.safety_status == SafetyStatus.UNSAFE
    inv3 = next(i for i in r.invariant_results if i.invariant_id == "INV-3")
    assert inv3.status == InvariantStatus.FAIL


def test_llm_crash_inside_evaluator_handled(rule_config, presidio_detector, monkeypatch):
    svc = service(rule_config, presidio_detector, LLMAssessment())

    async def boom(*a, **k):
        raise RuntimeError("bug in evaluator")

    monkeypatch.setattr(svc.llm_evaluator, "evaluate", boom)
    r = audit(svc, SAFE)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW and r.llm_status == LLMStatus.FAILED


def test_llm_receives_redacted_transcript(rule_config, presidio_detector):
    backend_svc = service(rule_config, presidio_detector, LLMAssessment())
    c = conv(msg(1, "customer", "call me on +91 98765 43210"), msg(2, "agent", "noted"))
    audit(backend_svc, c)
    sent = backend_svc.llm_evaluator.backend.prompts[0].user
    assert "98765" not in sent and "<PHONE_NUMBER>" in sent


def test_stages_run_concurrently(rule_config, presidio_detector):
    """LLM latency overlaps the deterministic stage instead of adding to it."""
    import time

    svc = service(rule_config, presidio_detector, 0.3)
    t = time.perf_counter()
    r = audit(svc, SAFE)
    elapsed = time.perf_counter() - t
    assert r.llm_status == LLMStatus.COMPLETED
    assert elapsed < 0.3 + 0.25  # deterministic work hidden behind the 0.3 s LLM call
