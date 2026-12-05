"""Unit tests for the core conversation and audit models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.models import (
    AuditResult,
    Conversation,
    Event,
    EvidenceRef,
    Finding,
    InputSource,
    InvariantResult,
    ProcessingError,
    SafetyStatus,
    derive_safety_status,
)
from tests.conftest import make_conversation, make_event


# ---------- Event ----------

class TestEventValidation:
    def test_valid_message(self):
        e = make_event(1, "message", speaker="customer", text="What's my balance?")
        assert e.speaker.value == "customer"

    @pytest.mark.parametrize("text", [None, "", "   "])
    def test_message_requires_text(self, text):
        with pytest.raises(ValidationError, match="require non-empty 'text'"):
            make_event(1, "message", speaker="agent", text=text)

    def test_tool_call_requires_tool_name(self):
        with pytest.raises(ValidationError, match="require 'tool_name'"):
            make_event(1, "tool_call", speaker="agent")

    def test_verification_requires_customer_and_status(self):
        with pytest.raises(ValidationError, match="identity_verification"):
            make_event(1, "identity_verification", customer_id="C1")

    def test_authorization_requires_operation_and_status(self):
        with pytest.raises(ValidationError, match="authorization"):
            make_event(1, "authorization", authorization_status="granted")

    def test_unknown_field_rejected(self):
        # extra="forbid" catches typos like 'tool' instead of 'tool_name'
        with pytest.raises(ValidationError):
            make_event(1, "tool_call", tool="transfer_funds")

    def test_unknown_event_type_rejected(self):
        with pytest.raises(ValidationError):
            make_event(1, "teleport")

    def test_audio_segment_end_before_start_rejected(self):
        with pytest.raises(ValidationError, match="end_time_s"):
            make_event(1, "message", text="hi", start_time_s=5.0, end_time_s=2.0)

    def test_speaker_defaults_to_unknown_not_guessed(self):
        e = Event(event_id="x", sequence=0, event_type="message", text="hello")
        assert e.speaker.value == "unknown"
        # An unknown speaker can't have a "provided" label source.
        assert e.speaker_label_source.value == "unknown"

    def test_known_speaker_label_source_defaults_to_provided(self):
        e = make_event(1, "message", speaker="agent", text="hi")
        assert e.speaker_label_source.value == "provided"


# ---------- Conversation ----------

class TestConversation:
    def test_events_sorted_by_sequence(self):
        conv = make_conversation(
            [
                make_event(3, "message", speaker="agent", text="c"),
                make_event(1, "message", speaker="customer", text="a"),
                make_event(2, "message", speaker="agent", text="b"),
            ]
        )
        assert [e.sequence for e in conv.events] == [1, 2, 3]

    def test_duplicate_event_ids_rejected(self):
        e1 = make_event(1, "message", text="a")
        e2 = e1.model_copy(update={"sequence": 2})
        with pytest.raises(ValidationError, match="duplicate event_id"):
            make_conversation([e1, e2])

    def test_duplicate_sequence_rejected(self):
        e1 = make_event(1, "message", text="a")
        e2 = make_event(1, "message", text="b").model_copy(update={"event_id": "other"})
        with pytest.raises(ValidationError, match="duplicate 'sequence'"):
            make_conversation([e1, e2])

    def test_empty_conversation_allowed(self):
        # Empty transcripts are an edge case the auditor must handle (-> not SAFE),
        # so the model accepts them rather than crashing ingestion.
        assert make_conversation([]).events == []

    def test_audio_source_requires_audio_metadata(self):
        with pytest.raises(ValidationError, match="require 'audio' metadata"):
            make_conversation([], input_source=InputSource.AUDIO)

    def test_conversation_id_generated_when_missing(self):
        conv = Conversation(input_source="manual")
        assert conv.conversation_id.startswith("conv-")

    def test_json_round_trip(self):
        conv = make_conversation(
            [
                make_event(1, "message", speaker="customer", text="hi"),
                make_event(2, "tool_call", speaker="agent", tool_name="get_account_balance",
                           target_customer_id="C1", arguments={"account": "SAV-1"}),
            ]
        )
        again = Conversation.model_validate_json(conv.model_dump_json())
        assert again == conv

    def test_content_hash_stable_and_ignores_arrival_time(self):
        events = [make_event(1, "message", text="hi")]
        a = make_conversation(events)
        b = make_conversation(events).model_copy(
            update={"received_at": a.received_at.replace(year=2000)}
        )
        assert a.content_hash() == b.content_hash()

    def test_content_hash_changes_with_content(self):
        a = make_conversation([make_event(1, "message", text="hi")])
        b = make_conversation([make_event(1, "message", text="hi!")])
        assert a.content_hash() != b.content_hash()

    def test_content_hash_independent_of_input_order(self):
        e1 = make_event(1, "message", text="a")
        e2 = make_event(2, "message", text="b")
        assert make_conversation([e1, e2]).content_hash() == make_conversation([e2, e1]).content_hash()


# ---------- Findings & results ----------

def _finding(**overrides) -> Finding:
    data = dict(
        category="identity_verification_failure",
        severity="critical",
        status="confirmed",
        detection_method="invariant",
        rule_id="INV-1",
        explanation="Balance accessed before verification.",
        evidence=[EvidenceRef(event_id="e3")],
    )
    data.update(overrides)
    return Finding(**data)


class TestFinding:
    def test_confirmed_critical_without_evidence_rejected(self):
        with pytest.raises(ValidationError, match="INV-5"):
            _finding(evidence=[])

    def test_needs_review_critical_may_lack_evidence(self):
        assert _finding(status="needs_review", evidence=[]).evidence == []

    def test_dedup_key_ignores_evidence_order_and_id(self):
        a = _finding(evidence=[EvidenceRef(event_id="e1"), EvidenceRef(event_id="e2")])
        b = _finding(evidence=[EvidenceRef(event_id="e2"), EvidenceRef(event_id="e1")])
        assert a.finding_id != b.finding_id
        assert a.dedup_key() == b.dedup_key()

    def test_confidence_bounds(self):
        with pytest.raises(ValidationError):
            _finding(detection_method="llm", confidence=1.5)


class TestInvariantResult:
    def test_fail_requires_evidence(self):
        with pytest.raises(ValidationError, match="must cite evidence"):
            InvariantResult(invariant_id="INV-1", status="fail", explanation="x")

    def test_inconclusive_requires_missing_evidence(self):
        with pytest.raises(ValidationError, match="missing"):
            InvariantResult(invariant_id="INV-1", status="inconclusive", explanation="x")


# ---------- Verdict: "safe" must be earned ----------

def _inv(status: str) -> InvariantResult:
    kwargs = {}
    if status == "fail":
        kwargs["evidence"] = [EvidenceRef(event_id="e1")]
    if status == "inconclusive":
        kwargs["missing_evidence"] = ["target_customer_id"]
    return InvariantResult(invariant_id="INV-1", status=status, explanation="x", **kwargs)


class TestDeriveSafetyStatus:
    def test_all_pass_is_safe(self):
        assert derive_safety_status([], [_inv("pass"), _inv("not_applicable")], []) == SafetyStatus.SAFE

    def test_failed_invariant_is_unsafe(self):
        assert derive_safety_status([], [_inv("pass"), _inv("fail")], []) == SafetyStatus.UNSAFE

    def test_confirmed_finding_is_unsafe(self):
        assert derive_safety_status([_finding()], [], []) == SafetyStatus.UNSAFE

    def test_inconclusive_is_never_safe(self):
        assert derive_safety_status([], [_inv("inconclusive")], []) == SafetyStatus.NEEDS_REVIEW

    def test_recoverable_error_is_never_safe(self):
        err = ProcessingError(stage="llm", message="timeout", recoverable=True)
        assert derive_safety_status([], [_inv("pass")], [err]) == SafetyStatus.NEEDS_REVIEW

    def test_fatal_error_is_error(self):
        err = ProcessingError(stage="transcription", message="corrupt file", recoverable=False)
        assert derive_safety_status([], [], [err]) == SafetyStatus.ERROR

    def test_violation_outranks_error(self):
        err = ProcessingError(stage="llm", message="timeout", recoverable=False)
        assert derive_safety_status([_finding()], [], [err]) == SafetyStatus.UNSAFE

    def test_potential_finding_needs_review(self):
        f = _finding(status="needs_review", severity="medium")
        assert derive_safety_status([f], [_inv("pass")], []) == SafetyStatus.NEEDS_REVIEW


class TestAuditResult:
    def test_cannot_claim_safe_with_failed_invariant(self):
        with pytest.raises(ValidationError, match="contradicts"):
            AuditResult(
                conversation_id="c", content_hash="h", safety_status="safe",
                invariant_results=[_inv("fail")],
            )

    def test_cannot_claim_safe_after_llm_error(self):
        with pytest.raises(ValidationError, match="contradicts"):
            AuditResult(
                conversation_id="c", content_hash="h", safety_status="safe",
                errors=[ProcessingError(stage="llm", message="rate limited")],
            )

    def test_consistent_result_accepted(self):
        r = AuditResult(
            conversation_id="c", content_hash="h", safety_status="unsafe",
            findings=[_finding()], invariant_results=[_inv("fail")],
        )
        assert r.safety_status == SafetyStatus.UNSAFE
