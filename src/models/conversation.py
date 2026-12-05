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
    sequence: int = Field(ge=0)
    timestamp: datetime | None = None
    event_type: EventType
    speaker: Speaker = Speaker.UNKNOWN
    speaker_label_source: SpeakerLabelSource | None = None

    text: str | None = None

    tool_name: str | None = Field(default=None, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    target_customer_id: str | None = None
    parent_event_id: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)

    customer_id: str | None = None
    verification_status: VerificationStatus | None = None
    verification_method: str | None = None

    authorized_operation: str | None = None
    authorization_status: AuthorizationStatus | None = None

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
    format: str
    size_bytes: int = Field(ge=0)
    duration_s: float | None = Field(default=None, ge=0)
    transcription_model: str | None = None
    language: str | None = None
    transcript_reviewed: bool = False


class Conversation(BaseModel):
    """The normalised conversation that every input type is converted into."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(default_factory=lambda: f"conv-{uuid.uuid4()}", min_length=1)
    input_source: InputSource
    agent_id: str | None = None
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
