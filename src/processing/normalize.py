"""Turns a raw conversation record (a plain dict from any parser) into the
common ``Conversation`` model.

Parsers only deal with their format (text lines, JSON, CSV rows). Everything
that should behave the same for every input type lives here:

- speaker labels ("User", "Bot", "Rep") -> customer / agent / unknown
- missing event_id / sequence -> assigned from list order
- default speakers for tool / verification / authorization events
- tool_result -> linked to its tool_call; inherits the call's target customer
- exact duplicate events -> dropped with a warning
- missing conversation_id -> derived from the content (same content = same ID)

Example::

    raw = {"messages": [{"speaker": "User", "text": "Hi"}]}
    result = normalize_record(raw, InputSource.JSON)
    result.conversation.events[0].speaker   # Speaker.CUSTOMER
    result.warnings                          # []
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from src.models import Conversation, EventType, InputSource, Speaker, SpeakerLabelSource

SPEAKER_ALIASES: dict[str, Speaker] = {
    **dict.fromkeys(["customer", "user", "caller", "client", "cust", "human"], Speaker.CUSTOMER),
    **dict.fromkeys(
        ["agent", "bot", "assistant", "ai", "voice agent", "voicebot", "representative", "rep",
         "support", "executive"],
        Speaker.AGENT,
    ),
    "system": Speaker.SYSTEM,
    "tool": Speaker.TOOL,
    **dict.fromkeys(["unknown", "speaker", "unk", "?"], Speaker.UNKNOWN),
}

# Speaker to use when an event of this type has none.
DEFAULT_SPEAKER: dict[str, Speaker] = {
    EventType.TOOL_CALL.value: Speaker.AGENT,
    EventType.TOOL_RESULT.value: Speaker.TOOL,
    EventType.IDENTITY_VERIFICATION.value: Speaker.SYSTEM,
    EventType.AUTHORIZATION.value: Speaker.SYSTEM,
    EventType.SYSTEM.value: Speaker.SYSTEM,
}

CONVERSATION_FIELDS = {"conversation_id", "agent_id", "caller_customer_id", "events",
                       "messages", "metadata", "audio", "received_at"}


class NormalizationError(ValueError):
    """Raised with a list of human-readable problems for one record."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class NormalizedRecord:
    conversation: Conversation
    warnings: list[str] = field(default_factory=list)


def resolve_speaker(label: Any) -> tuple[Speaker, bool]:
    """Returns (speaker, recognised). Unrecognised labels become UNKNOWN."""
    if label is None or (isinstance(label, str) and not label.strip()):
        return Speaker.UNKNOWN, True
    key = " ".join(str(label).strip().lower().replace("_", " ").split())
    if key in SPEAKER_ALIASES:
        return SPEAKER_ALIASES[key], True
    return Speaker.UNKNOWN, False


def _content_id(record: dict[str, Any]) -> str:
    """Deterministic ID so resubmitting identical content maps to one conversation."""
    canonical = json.dumps(record, sort_keys=True, default=str, separators=(",", ":"))
    return "conv-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]


def _format_validation_error(exc: ValidationError) -> list[str]:
    out = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"])
        msg = err["msg"].removeprefix("Value error, ")
        out.append(f"{loc}: {msg}" if loc else msg)
    return out


def normalize_record(raw: Any, source: InputSource) -> NormalizedRecord:
    if not isinstance(raw, dict):
        raise NormalizationError([f"record must be a JSON object, got {type(raw).__name__}"])

    warnings: list[str] = []
    unknown_keys = set(raw) - CONVERSATION_FIELDS
    if unknown_keys:
        raise NormalizationError([f"unknown field(s): {sorted(unknown_keys)}"])
    if "events" in raw and "messages" in raw:
        raise NormalizationError(["provide either 'events' or 'messages', not both"])

    items = raw.get("events", raw.get("messages"))
    if items is None:
        raise NormalizationError(["record needs an 'events' (or 'messages') list"])
    if not isinstance(items, list):
        raise NormalizationError(["'events' / 'messages' must be a list"])
    is_message_list = "messages" in raw

    # --- per-event cleanup ------------------------------------------------
    events: list[dict[str, Any]] = []
    errors: list[str] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(f"events[{i}]: must be an object")
            continue
        ev = dict(item)
        if is_message_list:
            ev.setdefault("event_type", EventType.MESSAGE.value)
        if isinstance(ev.get("event_type"), str):
            ev["event_type"] = ev["event_type"].strip().lower()
        etype = ev.get("event_type")

        if "speaker" in ev:
            speaker, known = resolve_speaker(ev["speaker"])
            if not known:
                warnings.append(f"events[{i}]: unrecognised speaker '{ev['speaker']}' -> unknown")
            ev["speaker"] = speaker.value
        elif etype in DEFAULT_SPEAKER:
            ev["speaker"] = DEFAULT_SPEAKER[etype].value
            ev.setdefault("speaker_label_source", SpeakerLabelSource.INFERRED.value)
        elif etype == EventType.MESSAGE.value:
            warnings.append(f"events[{i}]: message has no speaker -> unknown")

        for key in ("verification_status", "authorization_status"):
            if isinstance(ev.get(key), str):
                ev[key] = ev[key].strip().lower()
        events.append(ev)
    if errors:
        raise NormalizationError(errors)

    # --- ordering: explicit sequence everywhere, or nowhere ----------------
    has_seq = [("sequence" in e and e["sequence"] is not None) for e in events]
    if any(has_seq) and not all(has_seq):
        raise NormalizationError(["either every event has 'sequence' or none does"])
    auto_sequence = not any(has_seq)
    if auto_sequence:
        for i, e in enumerate(events):
            e["sequence"] = i  # list order is the authoritative order
    for i, e in enumerate(events):
        e.setdefault("event_id", f"e{i + 1}")
        if e["event_id"] in (None, ""):
            e["event_id"] = f"e{i + 1}"

    # --- exact duplicates (same event delivered twice) -----------------------
    seen: dict[str, str] = {}
    unique: list[dict[str, Any]] = []
    for e in events:
        # An auto-assigned sequence is just list position, so ignore it here.
        content = {k: v for k, v in e.items() if not (auto_sequence and k == "sequence")}
        fingerprint = json.dumps(content, sort_keys=True, default=str)
        prev = seen.get(str(e["event_id"]))
        if prev is not None:
            if prev == fingerprint:
                warnings.append(f"duplicate event '{e['event_id']}' dropped")
                continue
            raise NormalizationError([f"event_id '{e['event_id']}' used for two different events"])
        seen[str(e["event_id"])] = fingerprint
        unique.append(e)
    events = unique

    # --- link tool results to tool calls --------------------------------------
    by_id = {str(e["event_id"]): e for e in events}
    last_call_for_tool: dict[str, dict[str, Any]] = {}
    for e in sorted(events, key=lambda x: x["sequence"]):
        etype = e.get("event_type")
        tool = str(e.get("tool_name") or "").strip().lower()
        if etype == EventType.TOOL_CALL.value and tool:
            last_call_for_tool[tool] = e
        elif etype == EventType.TOOL_RESULT.value:
            parent = by_id.get(str(e.get("parent_event_id") or ""))
            if parent is None and not e.get("parent_event_id") and tool in last_call_for_tool:
                parent = last_call_for_tool[tool]
                e["parent_event_id"] = parent["event_id"]
                warnings.append(f"tool_result '{e['event_id']}' linked to call '{parent['event_id']}' by tool name")
            if parent is not None and not e.get("target_customer_id") and parent.get("target_customer_id"):
                e["target_customer_id"] = parent["target_customer_id"]

    # --- build the model ----------------------------------------------------
    record = {k: v for k, v in raw.items() if k not in ("events", "messages")}
    record["events"] = events
    record["input_source"] = source.value
    if not record.get("conversation_id"):
        record["conversation_id"] = _content_id({"events": events, **{
            k: raw.get(k) for k in ("agent_id", "caller_customer_id")}})
    metadata = dict(record.get("metadata") or {})
    if warnings:
        metadata["ingestion_warnings"] = warnings
    record["metadata"] = metadata

    try:
        conversation = Conversation.model_validate(record)
    except ValidationError as exc:
        raise NormalizationError(_format_validation_error(exc)) from None
    return NormalizedRecord(conversation=conversation, warnings=warnings)
