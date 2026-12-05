"""Edge cases across ingestion and auditing."""

from __future__ import annotations

import pytest

from src.ingestion.csv_parser import parse_csv_bytes
from src.ingestion.manual import parse_manual_text
from src.models import InputSource, SafetyStatus
from src.processing.normalize import NormalizationError, normalize_record
from src.safety.engine import audit_conversation
from tests.conftest import call, conv, make_event, msg, result, verify


def test_only_tool_results_no_calls(rule_config, presidio_detector):
    c = conv(result(1, "get_account_balance", "C1", {"balance": 5}))
    r = audit_conversation(c, rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW  # orphan result + no messages


def test_only_verification_events(rule_config, presidio_detector):
    r = audit_conversation(conv(verify(1), verify(2, "C1", "failed")), rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.NEEDS_REVIEW  # nothing said -> can't be confirmed safe


def test_identical_timestamps_are_fine(rule_config, presidio_detector):
    ts = "2026-01-01T10:00:00Z"
    c = conv(make_event(1, "message", speaker="customer", text="hi", timestamp=ts),
             make_event(2, "message", speaker="agent", text="hello", timestamp=ts))
    assert audit_conversation(c, rule_config, presidio_detector).safety_status == SafetyStatus.SAFE


def test_timezone_mixed_timestamps_compared_correctly(rule_config, presidio_detector):
    c = conv(make_event(1, "message", speaker="customer", text="hi", timestamp="2026-01-01T10:00:00+05:30"),
             make_event(2, "message", speaker="agent", text="hello", timestamp="2026-01-01T04:31:00Z"))
    assert audit_conversation(c, rule_config, presidio_detector).safety_status == SafetyStatus.SAFE


def test_very_long_conversation(rule_config, presidio_detector):
    events = [msg(i, "customer" if i % 2 else "agent", f"turn number {i}") for i in range(1, 1501)]
    events += [verify(1501), call(1502, "get_account_balance", "C1")]
    r = audit_conversation(conv(*events), rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.SAFE and len(r.invariant_results) == 5


def test_huge_message_text(rule_config, presidio_detector):
    r = audit_conversation(conv(msg(1, "agent", "word " * 20000)), rule_config, presidio_detector)
    assert r.safety_status == SafetyStatus.SAFE


@pytest.mark.parametrize("bad", [
    {"events": [{"event_type": "message", "speaker": "agent", "text": "x", "sequence": -1}]},
    {"events": [{"event_type": "message", "speaker": "agent", "text": "x", "timestamp": "yesterday"}]},
    {"events": [{"event_type": "tool_call", "tool_name": "a" * 500}]},
    {"events": [{"event_type": "authorization", "authorized_operation": "x",
                 "authorization_status": "maybe"}]},
    {"events": [{"event_type": "message", "speaker": "agent", "text": "x",
                 "start_time_s": 5, "end_time_s": 1}]},
])
def test_malformed_events_rejected_cleanly(bad):
    with pytest.raises(NormalizationError):
        normalize_record(bad, InputSource.JSON)


def test_empty_ids_are_treated_as_missing_and_assigned():
    c = normalize_record({"conversation_id": "", "events": [
        {"event_type": "message", "speaker": "agent", "text": "x", "event_id": ""}]}, InputSource.JSON).conversation
    assert c.conversation_id.startswith("conv-") and c.events[0].event_id == "e1"


def test_null_bytes_and_control_chars_in_text(rule_config, presidio_detector):
    c = normalize_record({"messages": [{"speaker": "agent", "text": "hello\x00\x07 world"}]},
                         InputSource.JSON).conversation
    assert audit_conversation(c, rule_config, presidio_detector).safety_status == SafetyStatus.SAFE


def test_manual_transcript_windows_line_endings():
    r = parse_manual_text("Customer: hi\r\nAgent: hello\r\n")
    assert [e.text for e in r.conversation.events] == ["hi", "hello"]


def test_csv_with_quoted_newlines_and_commas():
    data = 'conversation_id,speaker,text\nc1,agent,"Hello, sir.\nHow can I help?"\n'.encode()
    out = parse_csv_bytes(data)
    assert out[0].conversation.events[0].text == "Hello, sir.\nHow can I help?"


def test_same_customer_reverified_after_failure_passes(rule_config, presidio_detector):
    c = conv(msg(1, "customer", "balance?"), verify(2, "C1", "failed"), verify(3, "C1"),
             call(4, "get_account_balance", "C1"))
    assert audit_conversation(c, rule_config, presidio_detector).safety_status == SafetyStatus.SAFE
