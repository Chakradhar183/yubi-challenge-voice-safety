"""Parses a typed / pasted transcript into a conversation record.

Accepted format (one turn per line, blank lines ignored)::

    [00:03] Customer: I want to check my account balance.
    Agent: Please verify your identity first.
      I'll send you an OTP.            <- no label: continues the previous turn

- Labels are matched through the shared speaker aliases (User, Bot, Rep...).
  An unrecognised label becomes speaker "unknown" with a warning - we never
  guess who spoke.
- An optional leading ``[mm:ss]`` / ``[hh:mm:ss]`` becomes ``start_time_s``.
- Text alone can't contain tool calls or verification events; those only come
  from structured JSON/CSV logs.
"""

from __future__ import annotations

import re

from src.ingestion.common import IngestionError, ParsedRecord, to_parsed_record
from src.models import InputSource
from src.processing.normalize import resolve_speaker

_TIME = r"\[(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?)\]\s*"
# Label: up to 30 chars of letters/spaces/digits/_-, then ':' (not '://' URLs)
_LINE = re.compile(rf"^\s*(?:{_TIME})?(?P<label>[A-Za-z][\w \-]{{0,29}}?)\s*:(?!//)\s*(?P<text>.*)$")
_TIME_ONLY = re.compile(rf"^\s*{_TIME}(?P<text>.*)$")


def _seconds(stamp: str) -> float:
    parts = [float(p) for p in stamp.split(":")]
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def parse_manual_text(
    text: str,
    *,
    conversation_id: str | None = None,
    agent_id: str | None = None,
    caller_customer_id: str | None = None,
    max_chars: int = 100_000,
) -> ParsedRecord:
    if text is None or not text.strip():
        raise IngestionError("transcript is empty")
    if len(text) > max_chars:
        raise IngestionError(f"transcript is longer than {max_chars} characters")

    messages: list[dict] = []
    warnings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        m = _LINE.match(line)
        label = m.group("label") if m else None
        if m and resolve_speaker(label)[1] is False and messages and len(label.split()) > 2:
            # "Note that the fee is: 500" - a sentence with a colon, not a label.
            m = None
        if m:
            entry = {"speaker": label.strip(), "text": m.group("text").strip()}
            if m.group("time"):
                entry["start_time_s"] = _seconds(m.group("time"))
            messages.append(entry)
            continue
        t = _TIME_ONLY.match(line)
        if t and t.group("text").strip():
            messages.append({"speaker": "unknown", "text": t.group("text").strip(),
                             "start_time_s": _seconds(t.group("time"))})
            warnings.append(f"line {lineno}: no speaker label -> unknown")
        elif messages:
            messages[-1]["text"] = (messages[-1]["text"] + " " + line.strip()).strip()
        else:
            messages.append({"speaker": "unknown", "text": line.strip()})
            warnings.append(f"line {lineno}: no speaker label -> unknown")

    empty = [i for i, msg in enumerate(messages) if not msg["text"]]
    for i in reversed(empty):
        warnings.append(f"turn {i + 1} ('{messages[i]['speaker']}') has no text and was skipped")
        messages.pop(i)
    if not messages:
        raise IngestionError("no speaker turns found in transcript")

    raw = {"messages": messages}
    for key, value in (("conversation_id", conversation_id), ("agent_id", agent_id),
                       ("caller_customer_id", caller_customer_id)):
        if value:
            raw[key] = value
    return to_parsed_record(0, "manual transcript", raw, InputSource.MANUAL, warnings)
