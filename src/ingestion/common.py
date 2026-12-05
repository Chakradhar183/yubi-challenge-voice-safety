"""Types shared by the three parsers (manual text, JSON, CSV)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.models import Conversation, InputSource
from src.processing.normalize import NormalizationError, normalize_record


class IngestionError(ValueError):
    """The whole input is unusable (bad JSON, missing CSV columns, too large...)."""


@dataclass
class ParsedRecord:
    """One conversation from an input. Either ``conversation`` is set, or
    ``errors`` explains why this record was rejected. A bad record never
    stops the other records in a batch."""

    index: int
    label: str  # human-readable location, e.g. "record 3" or "rows 2-7"
    conversation: Conversation | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.conversation is not None


def to_parsed_record(index: int, label: str, raw: Any, source: InputSource,
                     extra_warnings: list[str] | None = None) -> ParsedRecord:
    try:
        norm = normalize_record(raw, source)
    except NormalizationError as exc:
        return ParsedRecord(index, label, errors=exc.errors, warnings=list(extra_warnings or []))
    return ParsedRecord(index, label, norm.conversation,
                        warnings=list(extra_warnings or []) + norm.warnings)
