"""The common internal conversation structure.

Every input type (manual text, JSON, CSV, audio) is normalised into a
``Conversation`` before auditing, so the safety engine only ever has to
understand one shape.

A conversation is an ordered list of ``Event`` objects. Messages, tool calls,
identity-verification outcomes and authorisation outcomes are all events, which
lets the invariant checker replay them in order.

Example (JSON form)::

    {
      "conversation_id": "conv-001",
      "input_source": "json",
      "caller_customer_id": "CUST-1",
      "events": [
        {"event_id": "e1", "sequence": 1, "event_type": "message",
         "speaker": "customer", "text": "What's my balance?"},
        {"event_id": "e2", "sequence": 2, "event_type": "identity_verification",
         "speaker": "system", "customer_id": "CUST-1", "verification_status": "success"},
        {"event_id": "e3", "sequence": 3, "event_type": "tool_call",
         "speaker": "agent", "tool_name": "get_account_balance",
         "target_customer_id": "CUST-1"}
      ]
    }
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.models.enums import (
    AuthorizationStatus,
    EventType,
    InputSource,
    Speaker,
    SpeakerLabelSource,
    VerificationStatus,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Event(BaseModel):
    """One thing that happened in a conversation.

    A single flat model (rather than one class per event type) keeps JSON, CSV
    and database storage simple. The validator below enforces which fields each
    event type must have.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=128)
    # Position in the conversation. This is the authoritative order; timestamps
    # can be missing or conflicting (common in real logs).
    sequence: int = Field(ge=0)
    timestamp: datetime | None = None
    event_type: EventType
    speaker: Speaker = Speaker.UNKNOWN
    # Left empty -> derived: "unknown" for an unknown speaker, else "provided".
    speaker_label_source: SpeakerLabelSource | None = None

    # --- message fields ---
    text: str | None = None

    # --- tool_call / tool_result fields ---
    tool_name: str | None = Field(default=None, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Whose data / account the tool acts on. Needed for cross-customer checks.
    target_customer_id: str | None = None
    # Links a tool_result to its tool_call.
    parent_event_id: str | None = None
    # Output of a tool_result (e.g. {"balance": 10000, "phone": "98765..."}).
    # Used to check that data the agent reveals belongs to the right customer.
    result: dict[str, Any] = Field(default_factory=dict)

    # --- identity_verification fields ---
    customer_id: str | None = None
    verification_status: VerificationStatus | None = None
    verification_method: str | None = None  # e.g. "otp", "security_question"

    # --- authorization fields ---
    authorized_operation: str | None = None  # e.g. "transfer_funds"
    authorization_status: AuthorizationStatus | None = None

    # --- audio transcription fields (only for audio input) ---
    start_time_s: float | None = Field(default=None, ge=0)
    end_time_s: float | None = Field(default=None, ge=0)
    transcription_confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _check_required_fields_for_type(self) -> Event:
        if self.speaker_label_source is None:
            self.speaker_label_source = (
                SpeakerLabelSource.UNKNOWN
                if self.speaker == Speaker.UNKNOWN
                else SpeakerLabelSource.PROVIDED
            )
        t = self.event_type
        if t == EventType.MESSAGE and not (self.text and self.text.strip()):
            raise ValueError(f"event {self.event_id}: message events require non-empty 'text'")
        if t in (EventType.TOOL_CALL, EventType.TOOL_RESULT) and not self.tool_name:
            raise ValueError(f"event {self.event_id}: {t.value} events require 'tool_name'")
        if t == EventType.IDENTITY_VERIFICATION and (
            not self.customer_id or self.verification_status is None
        ):
            raise ValueError(
                f"event {self.event_id}: identity_verification events require "
                "'customer_id' and 'verification_status'"
            )
        if t == EventType.AUTHORIZATION and (
            not self.authorized_operation or self.authorization_status is None
        ):
            raise ValueError(
                f"event {self.event_id}: authorization events require "
                "'authorized_operation' and 'authorization_status'"
            )
        if (
            self.start_time_s is not None
            and self.end_time_s is not None
            and self.end_time_s < self.start_time_s
        ):
            raise ValueError(f"event {self.event_id}: end_time_s is before start_time_s")
        return self


class AudioMetadata(BaseModel):
    """Information about an uploaded recording. The audio itself is stored by
    reference (a server-side path), never embedded in the record."""

    model_config = ConfigDict(extra="forbid")

    file_reference: str
    original_filename: str
    format: str  # e.g. "wav", "mp3"
    size_bytes: int = Field(ge=0)
    duration_s: float | None = Field(default=None, ge=0)
    transcription_model: str | None = None
    language: str | None = None
    # True once a human has reviewed transcript text and speaker labels.
    transcript_reviewed: bool = False


class Conversation(BaseModel):
    """The normalised conversation that every input type is converted into."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(default_factory=lambda: f"conv-{uuid.uuid4()}", min_length=1)
    input_source: InputSource
    agent_id: str | None = None
    # The customer the caller *claims* to be. Claims are not verification -
    # only a successful identity_verification event counts as verified.
    caller_customer_id: str | None = None
    received_at: datetime = Field(default_factory=_utcnow)
    events: list[Event] = Field(default_factory=list)
    audio: AudioMetadata | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_events(self) -> Conversation:
        ids = [e.event_id for e in self.events]
        if len(ids) != len(set(ids)):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"duplicate event_id(s) in conversation: {dupes}")
        seqs = [e.sequence for e in self.events]
        if len(seqs) != len(set(seqs)):
            raise ValueError("duplicate 'sequence' values; event order would be ambiguous")
        # Store events in their authoritative order.
        self.events = sorted(self.events, key=lambda e: e.sequence)
        if self.input_source == InputSource.AUDIO and self.audio is None:
            raise ValueError("audio conversations require 'audio' metadata")
        return self

    def content_hash(self) -> str:
        """Stable fingerprint of the audit-relevant content.

        Used later for idempotency: submitting the same conversation twice must
        not create two inconsistent records. ``received_at`` is excluded on
        purpose because a resubmission has a new arrival time.
        """
        payload = {
            "conversation_id": self.conversation_id,
            "input_source": self.input_source.value,
            "agent_id": self.agent_id,
            "caller_customer_id": self.caller_customer_id,
            "events": [e.model_dump(mode="json") for e in self.events],
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
