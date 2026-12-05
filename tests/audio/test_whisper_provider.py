"""Real Whisper API connectivity. Skipped unless OPENAI_API_KEY is set:

    OPENAI_API_KEY=sk-... python -m pytest -m provider tests/audio/test_whisper_provider.py
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.audio.validation import validate_audio
from src.transcription.whisper import TranscriptionFailed, TranscriptionRunner, build_transcriber
from src.utils.settings import Settings

transcriber = build_transcriber(Settings()) if Settings().whisper_mode == "api" else None
pytestmark = [pytest.mark.provider,
              pytest.mark.skipif(transcriber is None, reason="no Whisper API key configured")]


def test_real_whisper_call_completes():
    path = Path(__file__).parent / "fixtures" / "tone.wav"
    info = validate_audio(path.read_bytes(), "tone.wav", allowed_formats=["wav"], max_mb=5,
                          max_seconds=60, min_seconds=0.1)
    try:
        result = asyncio.run(TranscriptionRunner(transcriber, max_retries=0).run(path, info))
        assert result.model  # a tone has no speech; any well-formed answer is fine
    except TranscriptionFailed as exc:
        pytest.fail(f"provider call failed: {exc}")
