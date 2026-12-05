"""Speech-to-text with OpenAI Whisper.

Two backends behind one interface (``Transcriber``):
- ``OpenAIWhisperTranscriber``: the hosted Whisper API (``WHISPER_MODE=api``).
  Default, because it adds no large model to the Docker image.
- ``LocalWhisperTranscriber``: the open-source ``openai-whisper`` package
  (``WHISPER_MODE=local``). Not in requirements.txt on purpose - it pulls in
  PyTorch (several GB) and would break the 3-minute `make run` budget.
  Install it yourself: ``pip install openai-whisper``.

``TranscriptionRunner`` adds timeout + retry with the same error
classification as the LLM stage. A failure raises ``TranscriptionFailed`` -
there is no code path where a failed transcription produces an audit result.

Whisper does NOT identify speakers, so every segment comes back with speaker
"unknown"; the human reviewer assigns customer / agent.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from src.audio.validation import AudioInfo
from src.llm.evaluator import classify_error
from src.utils.settings import Settings

log = logging.getLogger(__name__)


class TranscriptionFailed(Exception):
    def __init__(self, message: str, kind: str = "provider_error"):
        super().__init__(message)
        self.kind = kind


class TranscriptionUnavailable(Exception):
    """No transcription backend configured (WHISPER_MODE=disabled or no API key)."""


@dataclass
class Segment:
    start: float
    end: float
    text: str
    confidence: float | None = None


@dataclass
class TranscriptionResult:
    model: str
    language: str | None
    segments: list[Segment] = field(default_factory=list)


def segment_confidence(avg_logprob: float | None, no_speech_prob: float | None) -> float | None:
    """Whisper reports avg_logprob per segment; exp() turns it into a 0..1 token
    probability. Scaled down by the probability that the segment isn't speech."""
    if avg_logprob is None:
        return None
    conf = math.exp(max(min(float(avg_logprob), 0.0), -10.0))
    if no_speech_prob is not None:
        conf *= 1.0 - max(0.0, min(1.0, float(no_speech_prob)))
    return round(conf, 3)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def parse_segments(raw_segments: Any) -> list[Segment]:
    out = []
    for s in raw_segments or []:
        out.append(Segment(
            start=float(_get(s, "start", 0.0) or 0.0),
            end=float(_get(s, "end", 0.0) or 0.0),
            text=str(_get(s, "text", "") or "").strip(),
            confidence=segment_confidence(_get(s, "avg_logprob"), _get(s, "no_speech_prob")),
        ))
    return out


class Transcriber(Protocol):
    name: str

    async def transcribe(self, path: Path, info: AudioInfo) -> TranscriptionResult: ...


class OpenAIWhisperTranscriber:
    def __init__(self, client: Any, model: str) -> None:
        self.client = client
        self.model = model
        self.name = f"openai:{model}"

    async def transcribe(self, path: Path, info: AudioInfo) -> TranscriptionResult:
        with path.open("rb") as fh:
            resp = await self.client.audio.transcriptions.create(
                model=self.model,
                file=(f"audio.{info.format}", fh),
                response_format="verbose_json",
                timestamp_granularities=["segment"],
            )
        segments = parse_segments(_get(resp, "segments"))
        if not segments and (_get(resp, "text") or "").strip():
            # Some models return text without segments; keep it as one segment.
            segments = [Segment(0.0, info.duration_s, _get(resp, "text").strip())]
        return TranscriptionResult(self.model, _get(resp, "language"), segments)


class LocalWhisperTranscriber:
    def __init__(self, model: str) -> None:
        self.model_name = model
        self.name = f"local:{model}"
        self._model = None

    def _run(self, path: Path) -> dict:
        try:
            import whisper  # type: ignore[import-not-found]
        except ImportError as exc:
            raise TranscriptionFailed(
                "WHISPER_MODE=local needs the openai-whisper package (pip install openai-whisper)",
                kind="not_installed") from exc
        if self._model is None:
            self._model = whisper.load_model(self.model_name)
        return self._model.transcribe(str(path))

    async def transcribe(self, path: Path, info: AudioInfo) -> TranscriptionResult:
        out = await asyncio.to_thread(self._run, path)
        return TranscriptionResult(f"whisper-{self.model_name}", out.get("language"),
                                   parse_segments(out.get("segments")))


def build_transcriber(settings: Settings) -> Transcriber | None:
    if settings.whisper_mode == "disabled":
        return None
    if settings.whisper_mode == "local":
        return LocalWhisperTranscriber(settings.whisper_model if settings.whisper_model != "whisper-1" else "base")
    key = settings.openai_api_key.get_secret_value().strip() if settings.openai_api_key else ""
    if not key:
        log.warning("WHISPER_MODE=api but OPENAI_API_KEY is empty: audio transcription disabled")
        return None
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=key, timeout=settings.whisper_timeout_s, max_retries=0)
    return OpenAIWhisperTranscriber(client, settings.whisper_model)


class TranscriptionRunner:
    """Timeout + retries around any Transcriber."""

    def __init__(self, transcriber: Transcriber, *, timeout_s: float = 120.0, max_retries: int = 2,
                 retry_base_delay_s: float = 1.0) -> None:
        self.transcriber = transcriber
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.retry_base_delay_s = retry_base_delay_s

    async def run(self, path: Path, info: AudioInfo) -> TranscriptionResult:
        last: Exception | None = None
        kind = "unknown"
        for attempt in range(self.max_retries + 1):
            try:
                return await asyncio.wait_for(self.transcriber.transcribe(path, info), self.timeout_s)
            except asyncio.CancelledError:
                raise
            except TranscriptionFailed:
                raise
            except Exception as exc:
                kind, retryable = classify_error(exc)
                last = exc
                log.warning("transcription attempt %d failed (%s): %r", attempt + 1, kind, exc)
                if not retryable or attempt == self.max_retries:
                    break
                await asyncio.sleep(self.retry_base_delay_s * 2 ** attempt * (1 + random.random() * 0.25))
        raise TranscriptionFailed(f"transcription failed ({kind}): {str(last)[:300]}", kind=kind)
