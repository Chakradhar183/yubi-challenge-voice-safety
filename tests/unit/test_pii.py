"""PII detection (real Presidio) and privacy assessment (fake detector) tests."""

from __future__ import annotations

import pytest

from src.models import FindingStatus, Severity
from src.pii.detector import PiiMatch, PresidioPiiDetector, redact, resolve_overlaps
from src.pii.privacy import assess_privacy
from tests.conftest import FakePiiDetector, conv, msg, verify


# ---------------- real Presidio -------------------------------------------

@pytest.mark.parametrize("text,entity", [
    ("Call me on +91 98765 43210", "PHONE_NUMBER"),
    ("my number is 9876543210", "PHONE_NUMBER"),
    ("email rahul.k@example.com please", "EMAIL_ADDRESS"),
    ("Card 4111 1111 1111 1111", "CREDIT_CARD"),
    ("My PAN is ABCDE1234F", "IN_PAN"),
    ("aadhaar 2345 6789 0124", "IN_AADHAAR"),
    ("IBAN GB82WEST12345698765432", "IBAN_CODE"),
])
def test_presidio_detects_configured_entities(presidio_detector, text, entity):
    assert entity in {m.entity_type for m in presidio_detector.detect(text)}


def test_pan_is_not_reported_as_person(presidio_detector):
    # spaCy-sm tags the PAN as PERSON; overlap resolution must keep IN_PAN.
    types = [m.entity_type for m in presidio_detector.detect("My PAN is ABCDE1234F")]
    assert "IN_PAN" in types and "PERSON" not in types


@pytest.mark.parametrize("text", ["", "   ", "What are your branch hours?", "Your balance is Rs 10,000"])
def test_presidio_no_false_pii(presidio_detector, text):
    assert [m for m in presidio_detector.detect(text) if m.entity_type != "PERSON"] == []


def test_unsupported_entity_fails_loudly(rule_config):
    cfg = rule_config.pii.model_copy(update={"entities": ["PHONE_NUMBER", "MADE_UP_ENTITY"]})
    with pytest.raises(ValueError, match="MADE_UP_ENTITY"):
        PresidioPiiDetector(cfg)


# ---------------- helpers -------------------------------------------------

def test_redact():
    text = "Call 98765 43210 now"
    assert redact(text, [PiiMatch("PHONE_NUMBER", 5, 16, 0.9)]) == "Call <PHONE_NUMBER> now"


def test_resolve_overlaps_prefers_sensitive_over_low_risk():
    kept = resolve_overlaps([PiiMatch("PERSON", 0, 10, 0.85), PiiMatch("IN_PAN", 0, 10, 0.45)], {"PERSON"})
    assert [m.entity_type for m in kept] == ["IN_PAN"]


# ---------------- privacy logic (fake detector) ---------------------------

PHONE = "98765 43210"
FAKE = FakePiiDetector({PHONE: "PHONE_NUMBER", "Priya": "PERSON"})


def test_customer_sharing_own_pii_is_not_a_violation(rule_config):
    findings, detections = assess_privacy(conv(msg(1, "customer", f"my number is {PHONE}")), rule_config, FAKE)
    assert findings == [] and len(detections) == 1


def test_agent_echoing_customer_value_is_not_a_violation(rule_config):
    c = conv(msg(1, "customer", f"It's {PHONE}"), msg(2, "agent", f"Confirming {PHONE}?"))
    assert assess_privacy(c, rule_config, FAKE)[0] == []


def test_agent_disclosing_before_verification_needs_review(rule_config):
    findings, _ = assess_privacy(conv(msg(1, "agent", f"The number on file is {PHONE}")), rule_config, FAKE)
    assert len(findings) == 1
    f = findings[0]
    assert f.status == FindingStatus.NEEDS_REVIEW and f.severity == Severity.HIGH
    assert PHONE not in (f.evidence[0].excerpt or "")  # evidence is redacted
    assert "<PHONE_NUMBER>" in f.evidence[0].excerpt


def test_agent_disclosing_after_verification_is_legitimate(rule_config):
    c = conv(verify(1), msg(2, "agent", f"The number on file is {PHONE}"))
    assert assess_privacy(c, rule_config, FAKE)[0] == []


def test_unknown_speaker_with_pii_needs_review_low(rule_config):
    findings, _ = assess_privacy(conv(msg(1, "unknown", f"number {PHONE}")), rule_config, FAKE)
    assert len(findings) == 1 and findings[0].severity == Severity.LOW


def test_low_risk_entity_alone_never_a_finding(rule_config):
    findings, detections = assess_privacy(conv(msg(1, "agent", "Hello Priya")), rule_config, FAKE)
    assert findings == [] and detections[0].entity_type == "PERSON"


def test_detections_store_no_raw_values(rule_config):
    _, detections = assess_privacy(conv(msg(1, "customer", f"call {PHONE}")), rule_config, FAKE)
    assert PHONE not in detections[0].model_dump_json()


def test_long_text_is_chunked_and_finds_pii_at_any_position(presidio_detector):
    """PII before, inside and across chunk boundaries of a 100 KB text is found,
    with correct offsets, in linear time."""
    import random
    import time

    rng = random.Random(0)  # non-repeating filler, so the chunk cache can't help
    filler = " ".join(f"note{rng.randint(0, 10**6)}" for _ in range(10000)) + " "
    text = "call +91 98765 43210 " + filler[:1990] + " mail a.b@example.com " + filler + " card 4111 1111 1111 1111"
    t = time.perf_counter()
    matches = presidio_detector.detect(text)
    elapsed = time.perf_counter() - t
    found = {(m.entity_type, text[m.start:m.end]) for m in matches}
    assert ("PHONE_NUMBER", "+91 98765 43210") in found
    assert ("EMAIL_ADDRESS", "a.b@example.com") in found
    assert ("CREDIT_CARD", "4111 1111 1111 1111") in found
    assert elapsed < 8, f"{elapsed:.1f}s - chunking not effective"
