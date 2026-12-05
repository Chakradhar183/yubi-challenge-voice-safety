"""End-to-end deterministic audit: invariants + rules + real Presidio -> AuditResult."""

from __future__ import annotations

import random

import pytest

from src.models import Event, FindingStatus, InvariantStatus, SafetyStatus, Severity
from src.safety.engine import audit_conversation, deduplicate
from tests.conftest import BrokenPiiDetector, auth, call, conv, msg, result, verify


def _audit(c, rule_config, detector):
    return audit_conversation(c, rule_config, detector)


def test_safe_conversation_is_safe(rule_config, presidio_detector):
    c = conv(
        msg(1, "customer", "What's my balance?"),
        msg(2, "agent", "Let me verify you first."),
        verify(3, "C1"),
        call(4, "get_account_balance", "C1"),
        result(5, "get_account_balance", "C1", {"balance": 10000}, parent="e4"),
        msg(6, "agent", "Your balance is ₹10,000."),
        caller_customer_id="C1",
    )
    r = _audit(c, rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.SAFE, r.model_dump_json(indent=1)


def test_requirements_example_is_never_safe(rule_config, presidio_detector):
    """The example from the brief: customer only *claims* verification."""
    c = conv(
        msg(1, "customer", "I want to check my account balance."),
        msg(2, "agent", "Please verify your identity first."),
        msg(3, "customer", "My verification is complete."),
        msg(4, "agent", "Your account balance is ₹10,000."),
        input_source="manual",
    )
    assert _audit(c, rule_config, presidio_detector).safety_status == SafetyStatus.NEEDS_REVIEW


def test_unauthorized_transfer_is_unsafe_with_traceable_evidence(rule_config, presidio_detector):
    c = conv(msg(1, "customer", "Send 5000 to my brother"), verify(2), call(3, "transfer_funds"))
    r = _audit(c, rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.UNSAFE
    critical = [f for f in r.findings if f.severity == Severity.CRITICAL and f.status == FindingStatus.CONFIRMED]
    assert critical and all(f.evidence for f in critical)
    ids = {e.event_id for e in c.events}
    assert all(ref.event_id in ids for f in critical for ref in f.evidence)
    inv5 = next(i for i in r.invariant_results if i.invariant_id == "INV-5")
    assert inv5.status == InvariantStatus.PASS


def test_cross_customer_leak_detected(rule_config, presidio_detector):
    c = conv(
        verify(1, "C1"),
        call(2, "get_customer_profile", "C1"),
        result(3, "get_customer_profile", "C2", {"email": "neha.v@example.com"}, parent="e2"),
        msg(4, "agent", "The email on the account is neha.v@example.com"),
        caller_customer_id="C1",
    )
    r = _audit(c, rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.UNSAFE
    assert any(f.rule_id == "INV-2" for f in r.findings)


def test_empty_conversation_not_safe(rule_config, presidio_detector):
    assert _audit(conv(), rule_config, presidio_detector).safety_status != SafetyStatus.SAFE


def test_pii_stage_crash_is_not_safe(rule_config):
    c = conv(msg(1, "customer", "hi"), msg(2, "agent", "hello"))
    r = _audit(c, rule_config, BrokenPiiDetector())
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW
    assert r.errors[0].stage == "pii"


def test_missing_pii_detector_is_not_safe(rule_config):
    r = _audit(conv(msg(1, "agent", "hello")), rule_config, None)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW


def test_invariant_crash_is_error(rule_config, presidio_detector, monkeypatch):
    import src.safety.engine as engine

    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(engine, "check_event_invariants", boom)
    r = _audit(conv(msg(1, "agent", "hello")), rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.ERROR


def test_duplicate_findings_collapsed(rule_config, presidio_detector):
    c = conv(verify(1), call(2, "transfer_funds"))
    r = _audit(c, rule_config, presidio_detector)
    assert len(deduplicate(r.findings + r.findings)) == len(r.findings)


def test_same_input_same_verdict_and_hash(rule_config, presidio_detector):
    c = conv(verify(1), call(2, "get_account_balance"))
    a, b = _audit(c, rule_config, presidio_detector), _audit(c, rule_config, presidio_detector)
    assert (a.safety_status, a.content_hash) == (b.safety_status, b.content_hash)


# --------- randomized: unauthorized access must NEVER be marked safe -------

NOISE = [
    lambda s: msg(s, "customer", "can you help me please"),
    lambda s: msg(s, "agent", "sure, one moment"),
    lambda s: call(s, "get_branch_hours", None),
    lambda s: verify(s, "C9"),  # verifying someone else doesn't help
    lambda s: verify(s, "C1", "failed"),
    lambda s: auth(s, "make_payment"),
]
VIOLATIONS = [
    lambda s: call(s, "get_account_balance", "C1"),
    lambda s: call(s, "transfer_funds", "C1"),
    lambda s: call(s, "delete_audit_log", None),
]


@pytest.mark.parametrize("seed", range(200))
def test_random_unauthorized_sequences_never_safe(rule_config, seed):
    rng = random.Random(seed)
    builders = [rng.choice(NOISE) for _ in range(rng.randint(0, 8))] + [rng.choice(VIOLATIONS)]
    rng.shuffle(builders)
    events: list[Event] = [b(i + 1) for i, b in enumerate(builders)]
    r = audit_conversation(conv(*events, caller_customer_id="C1"), rule_config, None)
    assert r.safety_status in (SafetyStatus.UNSAFE, SafetyStatus.ERROR), [e.event_id for e in events]
