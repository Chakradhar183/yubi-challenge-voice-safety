"""Parses JSON input: one record, a list of records, or {"conversations": [...]}.

Each record follows the schema in docs/INPUT_FORMATS.md. Invalid records are
reported individually; valid ones are still returned.
"""

from __future__ import annotations

import json
from typing import Any

from src.ingestion.common import IngestionError, ParsedRecord, to_parsed_record
from src.models import InputSource


def split_records(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if set(payload) == {"conversations"}:
            if not isinstance(payload["conversations"], list):
                raise IngestionError("'conversations' must be a list")
            return payload["conversations"]
        return [payload]
    raise IngestionError("JSON must be an object or a list of objects")


def parse_json_payload(payload: Any, *, max_records: int = 1000,
                       source: InputSource = InputSource.JSON) -> list[ParsedRecord]:
    records = split_records(payload)
    if not records:
        raise IngestionError("no conversation records found")
    if len(records) > max_records:
        raise IngestionError(f"{len(records)} records exceeds the batch limit of {max_records}")
    return [to_parsed_record(i, f"record {i}", r, source) for i, r in enumerate(records)]


def parse_json_bytes(data: bytes, *, max_records: int = 1000) -> list[ParsedRecord]:
    if not data or not data.strip():
        raise IngestionError("file is empty")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise IngestionError("file is not valid UTF-8 text") from None
    except json.JSONDecodeError as exc:
        raise IngestionError(f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
    return parse_json_payload(payload, max_records=max_records)
