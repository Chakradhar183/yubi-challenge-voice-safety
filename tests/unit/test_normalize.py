"""Unit tests for src/processing/normalize.py."""

from __future__ import annotations

import pytest

from src.models import InputSource, Speaker, SpeakerLabelSource
from src.processing.normalize import NormalizationError, normalize_record, resolve_speaker

J = InputSource.JSON


def _events(*evs):
    return {"events": list(evs)}


@pytest.mark.parametrize("label,expected", [
    ("Customer", Speaker.CUSTOMER), ("USER", Speaker.CUSTOMER), (" caller ", Speaker.CUSTOMER),
    ("Bot", Speaker.AGENT), ("voice_agent", Speaker.AGENT), ("Rep", Speaker.AGENT),
    ("system", Speaker.SYSTEM), (None, Speaker.UNKNOWN), ("", Speaker.UNKNOWN),
])
def test_resolve_speaker_aliases(label, expected):
    assert resolve_speaker(label)[0] == expected


def test_unrecognised_speaker_becomes_unknown_with_warning():
    r = normalize_record({"messages": [{"speaker": "Priya", "text": "hi"}]}, J)
    assert r.conversation.events[0].speaker == Speaker.UNKNOWN
    assert "unrecognised speaker" in r.warnings[0]


def test_message_without_speaker_warns():
    r = normalize_record(_events({"event_type": "message", "text": "hi"}), J)
    assert r.conversation.events[0].speaker == Speaker.UNKNOWN and r.warnings


def test_ids_and_sequence_assigned_from_list_order():
    r = normalize_record({"messages": [{"speaker": "customer", "text": "a"},
                                       {"speaker": "agent", "text": "b"}]}, J)
    evs = r.conversation.events
    assert [e.event_id for e in evs] == ["e1", "e2"]
    assert [e.sequence for e in evs] == [0, 1]


def test_explicit_sequence_respected():
    r = normalize_record(_events(
        {"event_type": "message", "speaker": "agent", "text": "second", "sequence": 2},
        {"event_type": "message", "speaker": "customer", "text": "first", "sequence": 1},
    ), J)
    assert [e.text for e in r.conversation.events] == ["first", "second"]


def test_mixed_sequence_rejected():
    with pytest.raises(NormalizationError, match="every event"):
        normalize_record(_events(
            {"event_type": "message", "speaker": "agent", "text": "a", "sequence": 1},
            {"event_type": "message", "speaker": "agent", "text": "b"},
        ), J)


def test_default_speakers_for_structured_events():
    r = normalize_record(_events(
        {"event_type": "identity_verification", "customer_id": "C1", "verification_status": "success"},
        {"event_type": "tool_call", "tool_name": "get_account_balance", "target_customer_id": "C1"},
        {"event_type": "tool_result", "tool_name": "get_account_balance", "result": {"balance": 5}},
    ), J)
    speakers = [e.speaker for e in r.conversation.events]
    assert speakers == [Speaker.SYSTEM, Speaker.AGENT, Speaker.TOOL]
    assert r.conversation.events[1].speaker_label_source == SpeakerLabelSource.INFERRED


def test_tool_result_linked_to_latest_matching_call_and_inherits_target():
    r = normalize_record(_events(
        {"event_type": "tool_call", "tool_name": "get_customer_profile", "target_customer_id": "C2"},
        {"event_type": "tool_result", "tool_name": "Get_Customer_Profile", "result": {"x": 1}},
    ), J)
    res = r.conversation.events[1]
    assert res.parent_event_id == "e1" and res.target_customer_id == "C2"
    assert any("linked" in w for w in r.warnings)


def test_explicit_parent_used_for_target():
    r = normalize_record(_events(
        {"event_id": "c1", "event_type": "tool_call", "tool_name": "get_customer_profile", "target_customer_id": "C9"},
        {"event_type": "tool_result", "tool_name": "get_customer_profile", "parent_event_id": "c1", "result": {}},
    ), J)
    assert r.conversation.events[1].target_customer_id == "C9"


def test_exact_duplicate_event_dropped():
    ev = {"event_id": "x1", "event_type": "message", "speaker": "agent", "text": "hello"}
    r = normalize_record(_events(ev, dict(ev)), J)
    assert len(r.conversation.events) == 1
    assert "duplicate" in r.warnings[0]


def test_conflicting_duplicate_id_rejected():
    with pytest.raises(NormalizationError, match="two different events"):
        normalize_record(_events(
            {"event_id": "x1", "event_type": "message", "speaker": "agent", "text": "hello"},
            {"event_id": "x1", "event_type": "message", "speaker": "agent", "text": "bye"},
        ), J)


def test_conversation_id_derived_from_content_is_stable():
    raw = {"messages": [{"speaker": "customer", "text": "hi"}]}
    a = normalize_record(raw, J).conversation.conversation_id
    b = normalize_record(raw, J).conversation.conversation_id
    c = normalize_record({"messages": [{"speaker": "customer", "text": "hi!"}]}, J).conversation.conversation_id
    assert a == b != c and a.startswith("conv-")


def test_enum_values_are_case_insensitive():
    r = normalize_record(_events({"event_type": "IDENTITY_VERIFICATION", "customer_id": "C1",
                                  "verification_status": "Success"}), J)
    assert r.conversation.events[0].verification_status.value == "success"


@pytest.mark.parametrize("raw,match", [
    ([], "must be a JSON object"),
    ({}, "needs an 'events'"),
    ({"events": "nope"}, "must be a list"),
    ({"events": [], "messages": []}, "not both"),
    ({"events": [1]}, "must be an object"),
    ({"events": [], "colour": "red"}, "unknown field"),
    ({"events": [{"event_type": "tool_call"}]}, "tool_name"),
    ({"events": [{"event_type": "teleport", "text": "x"}]}, "event_type"),
])
def test_malformed_records_rejected_with_clear_errors(raw, match):
    with pytest.raises(NormalizationError, match=match):
        normalize_record(raw, J)


def test_warnings_stored_in_metadata():
    r = normalize_record({"messages": [{"speaker": "Priya", "text": "hi"}]}, J)
    assert r.conversation.metadata["ingestion_warnings"] == r.warnings
