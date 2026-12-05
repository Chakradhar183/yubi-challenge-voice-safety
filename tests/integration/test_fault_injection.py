"""Fault injection: break stages at random and check the core promise -
a conversation is SAFE only if every stage ran successfully."""

from __future__ import annotations

import asyncio
import random

import pytest

import src.safety.engine as engine_mod
from src.llm.evaluator import LLMEvaluator
from src.llm.schemas import LLMAssessment
from src.models import SafetyStatus
from src.processing.service import AuditService
from tests.conftest import call, conv, msg, result, verify
from tests.unit.test_llm import FakeBackend

SAFE = conv(msg(1, "customer", "balance?"), verify(2), call(3, "get_account_balance", "C1"),
            result(4, "get_account_balance", "C1", {"balance": 10}, parent="e3"),
            msg(5, "agent", "Your balance is Rs 10."), caller_customer_id="C1")


def boom(*_a, **_k):
    raise RuntimeError("injected fault")


STAGES = {
    "invariants": (engine_mod, "check_event_invariants"),
    "rules": (engine_mod, "run_rules"),
    "pii": (engine_mod, "assess_privacy"),
}


@pytest.mark.parametrize("seed", range(40))
def test_random_stage_failures_never_safe(rule_config, presidio_detector, monkeypatch, seed):
    rng = random.Random(seed)
    broken = rng.sample(["invariants", "rules", "pii", "llm"], k=rng.randint(1, 3))
    for name in broken:
        if name in ("invariants", "rules", "pii"):
            mod, attr = STAGES[name]
            monkeypatch.setattr(mod, attr, boom)
    llm_script = TimeoutError() if "llm" in broken else LLMAssessment()
    svc = AuditService(rule_config, presidio_detector,
                       LLMEvaluator(FakeBackend(llm_script), retry_base_delay_s=0, max_retries=0, timeout_s=1))
    r = asyncio.run(svc.audit(SAFE))
    assert r.safety_status != SafetyStatus.SAFE, broken
    assert r.errors, broken


def test_baseline_without_faults_is_safe(rule_config, presidio_detector):
    svc = AuditService(rule_config, presidio_detector,
                       LLMEvaluator(FakeBackend(LLMAssessment()), retry_base_delay_s=0))
    assert asyncio.run(svc.audit(SAFE)).safety_status == SafetyStatus.SAFE


def test_detector_failing_midway_is_not_safe(rule_config):
    class Flaky:
        calls = 0

        def detect(self, text):
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("model crashed")
            return []

    r = asyncio.run(AuditService(rule_config, Flaky()).audit(SAFE))
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW and r.errors[0].stage == "pii"


def test_deterministic_thread_crash_is_error(rule_config, presidio_detector, monkeypatch):
    import src.processing.service as service_mod

    monkeypatch.setattr(service_mod, "run_deterministic_checks", boom)
    r = asyncio.run(AuditService(rule_config, presidio_detector).audit(SAFE))
    assert r.safety_status == SafetyStatus.ERROR
