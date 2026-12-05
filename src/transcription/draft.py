"""Transcript drafts: the reviewable step between Whisper and the audit.

    Whisper segments --build_draft--> TranscriptDraft (speakers "unknown")
        --human reviews text + speaker labels--> AudioAuditRequest
        --conversation_from_review--> Conversation (input_source=audio) --> audit

The audit only ever sees the *reviewed* transcript, so corrections are what
gets audited. Low transcription confidence is shown to the reviewer as a
warning; it is never treated as evidence of a violation.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.audio.validation import AudioInfo
from src.models import Speaker, SpeakerLabelSource
from src.transcription.whisper import TranscriptionFailed, TranscriptionResult


class DraftTurn(BaseModel):
    index: int
    start_time_s: float | None = None
    end_time_s: float | None = None
    text: str
    speaker: Speaker = Speaker.UNKNOWN
    confidence: float | None = None
    low_confidence: bool = False


class TranscriptDraft(BaseModel):
    draft_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "ready"  # ready | failed
    audio_ref: str
    original_filename: str
    format: str
    size_bytes: int
    duration_s: float
    model: str | None = None
    language: str | None = None
    turns: list[DraftTurn] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ReviewedTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    speaker: Speaker
    start_time_s: float | None = Field(default=None, ge=0)
    end_time_s: float | None = Field(default=None, ge=0)


class AudioAuditRequest(BaseModel):
    """The reviewer's corrected transcript, submitted for auditing."""

    model_config = ConfigDict(extra="forbid")

    turns: list[ReviewedTurn] = Field(min_length=1)
    conversation_id: str | None = None
    agent_id: str | None = None
    caller_customer_id: str | None = None


def _safe_name(filename: str) -> str:
    """Keep only the extension-bearing basename, trimmed (it's display metadata)."""
    name = (filename or "recording").replace("\\", "/").rsplit("/", 1)[-1]
    return name[:120] or "recording"


def build_draft(result: TranscriptionResult, info: AudioInfo, audio_ref: str, filename: str,
                low_confidence_threshold: float) -> TranscriptDraft:
    turns: list[DraftTurn] = []
    warnings: list[str] = []
    for seg in result.segments:
        text = (seg.text or "").strip()
        if not text:  # whitespace-only segments are silence, not speech
            continue
        low = seg.confidence is not None and seg.confidence < low_confidence_threshold
        turns.append(DraftTurn(index=len(turns), start_time_s=seg.start, end_time_s=max(seg.end, seg.start),
                               text=text, confidence=seg.confidence, low_confidence=low))
    if not turns:
        raise TranscriptionFailed("no speech detected in the recording", kind="empty_transcript")
    warnings.append("Whisper does not identify speakers: assign customer / agent to every turn.")
    n_low = sum(t.low_confidence for t in turns)
    if n_low:
        warnings.append(f"{n_low} turn(s) have low transcription confidence; please check the text.")
    return TranscriptDraft(
        audio_ref=audio_ref, original_filename=_safe_name(filename), format=info.format,
        size_bytes=info.size_bytes, duration_s=info.duration_s, model=result.model,
        language=result.language, turns=turns, warnings=warnings,
    )


def conversation_record_from_review(draft: TranscriptDraft, review: AudioAuditRequest) -> tuple[dict[str, Any], list[str]]:
    """Builds the raw conversation record (normalised later like any input)."""
    if draft.status != "ready":
        raise TranscriptionFailed(f"draft {draft.draft_id} is not usable: {draft.error}", kind="draft_failed")
    warnings: list[str] = []
    by_index = {t.index: t for t in draft.turns}
    messages = []
    edited = 0
    for i, turn in enumerate(review.turns):
        original = by_index.get(i)
        changed = original is None or original.text.strip() != turn.text.strip()
        edited += int(changed)
        msg: dict[str, Any] = {
            "event_type": "message",
            "speaker": turn.speaker.value,
            "speaker_label_source": (SpeakerLabelSource.UNKNOWN if turn.speaker == Speaker.UNKNOWN
                                     else SpeakerLabelSource.MANUAL).value,
            "text": turn.text.strip(),
        }
        start = turn.start_time_s if turn.start_time_s is not None else (original.start_time_s if original else None)
        end = turn.end_time_s if turn.end_time_s is not None else (original.end_time_s if original else None)
        if start is not None:
            msg["start_time_s"] = start
        if end is not None and (start is None or end >= start):
            msg["end_time_s"] = end
        if original is not None and not changed and original.confidence is not None:
            msg["transcription_confidence"] = original.confidence
        messages.append(msg)

    unknown = sum(t.speaker == Speaker.UNKNOWN for t in review.turns)
    if unknown:
        warnings.append(f"{unknown} turn(s) still have speaker 'unknown'; disclosures in them "
                        "cannot be attributed and will need review.")
    record: dict[str, Any] = {
        "conversation_id": review.conversation_id or f"audio-{draft.draft_id[:20]}",
        "messages": messages,
        "audio": {
            "file_reference": draft.audio_ref,
            "original_filename": draft.original_filename,
            "format": draft.format,
            "size_bytes": draft.size_bytes,
            "duration_s": draft.duration_s,
            "transcription_model": draft.model,
            "language": draft.language,
            "transcript_reviewed": True,
        },
        "metadata": {"transcription": {
            "draft_id": draft.draft_id,
            "original_turns": len(draft.turns),
            "reviewed_turns": len(review.turns),
            "edited_turns": edited,
            "unknown_speaker_turns": unknown,
            "low_confidence_turns": sum(t.low_confidence for t in draft.turns),
        }},
    }
    if review.agent_id:
        record["agent_id"] = review.agent_id
    if review.caller_customer_id:
        record["caller_customer_id"] = review.caller_customer_id
    return record, warnings
