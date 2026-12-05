"""Parses CSV uploads: one row per event, grouped into conversations by
``conversation_id`` (rows keep their file order within a conversation).

Minimal file (messages only)::

    conversation_id,speaker,text
    c1,customer,What's my balance?
    c1,agent,Please verify first.

Full column list and rules: docs/INPUT_FORMATS.md. Row numbers in error
messages match the line numbers a spreadsheet shows (header = row 1).
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from src.ingestion.common import IngestionError, ParsedRecord, to_parsed_record
from src.models import InputSource

REQUIRED_COLUMNS = {"conversation_id"}
# Per-conversation columns (same value on every row of a conversation).
CONVERSATION_COLUMNS = {"agent_id", "caller_customer_id"}
EVENT_COLUMNS = {
    "event_id", "sequence", "timestamp", "event_type", "speaker", "text",
    "tool_name", "arguments", "result", "target_customer_id", "parent_event_id",
    "customer_id", "verification_status", "verification_method",
    "authorized_operation", "authorization_status",
}
JSON_COLUMNS = {"arguments", "result"}
ALL_COLUMNS = REQUIRED_COLUMNS | CONVERSATION_COLUMNS | EVENT_COLUMNS


def _row_to_event(row: dict[str, str], rownum: int) -> tuple[dict[str, Any], list[str]]:
    event: dict[str, Any] = {}
    errors: list[str] = []
    for col in EVENT_COLUMNS:
        value = (row.get(col) or "").strip()
        if not value:
            continue
        if col in JSON_COLUMNS:
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                errors.append(f"row {rownum}: '{col}' is not valid JSON")
                continue
            if not isinstance(parsed, dict):
                errors.append(f"row {rownum}: '{col}' must be a JSON object")
                continue
            event[col] = parsed
        elif col == "sequence":
            try:
                event[col] = int(value)
            except ValueError:
                errors.append(f"row {rownum}: 'sequence' must be a whole number, got '{value}'")
        else:
            event[col] = value
    if "event_type" not in event:
        if "text" in event:
            event["event_type"] = "message"
        else:
            errors.append(f"row {rownum}: needs 'event_type' or 'text'")
    return event, errors


def parse_csv_bytes(data: bytes, *, max_records: int = 1000) -> list[ParsedRecord]:
    if not data or not data.strip():
        raise IngestionError("file is empty")
    try:
        text = data.decode("utf-8-sig")  # tolerate Excel's BOM
    except UnicodeDecodeError:
        raise IngestionError("file is not valid UTF-8 text") from None

    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise IngestionError("CSV has no header row")
    columns = {c.strip().lower() for c in reader.fieldnames if c}
    reader.fieldnames = [c.strip().lower() if c else c for c in reader.fieldnames]
    missing = REQUIRED_COLUMNS - columns
    if missing:
        raise IngestionError(f"missing required column(s): {sorted(missing)}")
    if not columns & {"event_type", "text"}:
        raise IngestionError("CSV needs an 'event_type' or 'text' column")
    file_warnings = [f"ignored unknown column '{c}'" for c in sorted(columns - ALL_COLUMNS)]

    # Group rows by conversation, keeping first-seen order.
    groups: dict[str, list[tuple[int, dict[str, str]]]] = {}
    row_errors: list[str] = []
    for rownum, row in enumerate(reader, start=2):
        if None in row:  # more cells than headers
            row_errors.append(f"row {rownum}: has more values than there are columns")
            continue
        if not any((v or "").strip() for v in row.values()):
            continue  # skip blank lines
        conv_id = (row.get("conversation_id") or "").strip()
        if not conv_id:
            row_errors.append(f"row {rownum}: missing conversation_id")
            continue
        groups.setdefault(conv_id, []).append((rownum, row))

    if not groups:
        raise IngestionError("no data rows found" + (f": {row_errors}" if row_errors else ""))
    if len(groups) > max_records:
        raise IngestionError(f"{len(groups)} conversations exceeds the batch limit of {max_records}")

    results: list[ParsedRecord] = []
    for index, (conv_id, rows) in enumerate(groups.items()):
        label = f"conversation '{conv_id}' (rows {rows[0][0]}-{rows[-1][0]})"
        errors: list[str] = []
        record: dict[str, Any] = {"conversation_id": conv_id, "events": []}
        for col in CONVERSATION_COLUMNS:
            values = {(r.get(col) or "").strip() for _, r in rows} - {""}
            if len(values) > 1:
                errors.append(f"'{col}' has conflicting values {sorted(values)}")
            elif values:
                record[col] = values.pop()
        for rownum, row in rows:
            event, errs = _row_to_event(row, rownum)
            errors += errs
            record["events"].append(event)
        if errors:
            results.append(ParsedRecord(index, label, errors=errors, warnings=list(file_warnings)))
        else:
            results.append(to_parsed_record(index, label, record, InputSource.CSV, file_warnings))

    if row_errors:
        # Rows that couldn't be assigned to any conversation.
        results.append(ParsedRecord(len(results), "unassigned rows", errors=row_errors))
    return results
