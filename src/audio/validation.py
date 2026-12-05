"""Validates uploaded recordings before anything else touches them.

Checks, in order (cheapest first):
1. not empty, not larger than MAX_AUDIO_MB
2. extension is an allowed format
3. the file's first bytes ("magic bytes") match that format - a text file
   renamed to .mp3 is rejected
4. the file can actually be parsed and has a duration (mutagen) - corrupted
   or truncated files are rejected
5. duration within [MIN_AUDIO_SECONDS, MAX_AUDIO_SECONDS]

Every rejection raises ``AudioValidationError`` with a user-facing message.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import PurePath

from src.ingestion.common import IngestionError


class AudioValidationError(IngestionError):
    """The upload is not a usable recording."""


@dataclass(frozen=True)
class AudioInfo:
    format: str
    size_bytes: int
    duration_s: float
    sample_rate: int | None
    channels: int | None


def _magic_matches(fmt: str, head: bytes) -> bool:
    if fmt == "wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if fmt == "mp3":
        return head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    if fmt in ("m4a", "mp4"):
        return head[4:8] == b"ftyp"
    if fmt == "ogg":
        return head[:4] == b"OggS"
    if fmt == "flac":
        return head[:4] == b"fLaC"
    return False


def validate_audio(data: bytes, filename: str, *, allowed_formats: list[str], max_mb: float,
                   max_seconds: float, min_seconds: float) -> AudioInfo:
    if not data:
        raise AudioValidationError("audio file is empty")
    if len(data) > max_mb * 1024 * 1024:
        raise AudioValidationError(f"audio file is larger than {max_mb} MB")

    ext = PurePath(filename or "").suffix.lower().lstrip(".")
    if ext not in allowed_formats:
        raise AudioValidationError(
            f"unsupported audio format '.{ext or '?'}'; allowed: {', '.join(allowed_formats)}")
    if not _magic_matches(ext, data[:16]):
        raise AudioValidationError(f"file content is not a valid .{ext} recording")

    try:
        import mutagen

        parsed = mutagen.File(io.BytesIO(data))
    except Exception as exc:
        raise AudioValidationError(f"audio file is corrupted or unreadable ({type(exc).__name__})") from None
    duration = getattr(getattr(parsed, "info", None), "length", None)
    if parsed is None or not duration or duration <= 0:
        raise AudioValidationError("audio file is corrupted or has no audio stream")
    if duration < min_seconds:
        raise AudioValidationError(f"recording is too short ({duration:.2f}s < {min_seconds}s)")
    if duration > max_seconds:
        raise AudioValidationError(f"recording is too long ({duration:.0f}s > {max_seconds:.0f}s)")

    info = parsed.info
    return AudioInfo(
        format=ext,
        size_bytes=len(data),
        duration_s=round(float(duration), 3),
        sample_rate=getattr(info, "sample_rate", None),
        channels=getattr(info, "channels", None),
    )
