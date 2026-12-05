"""Audio workflow: upload -> validate -> store -> transcribe -> draft -> review -> audit.

The final step goes through the same ``AuditService.process`` as manual text,
JSON and CSV, so audio conversations get identical checks and storage.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from src.audio.storage import AudioStore
from src.audio.validation import validate_audio
from src.database.repository import StorageStatus
from src.models import AuditResult, Conversation, InputSource
from src.processing.normalize import NormalizationError, normalize_record
from src.processing.service import AuditService
from src.transcription.draft import (
    AudioAuditRequest,
    TranscriptDraft,
    build_draft,
    conversation_record_from_review,
)
from src.transcription.whisper import TranscriptionFailed, TranscriptionRunner, TranscriptionUnavailable
from src.utils.settings import Settings

log = logging.getLogger(__name__)


class DraftNotFound(Exception):
    pass


class DraftStore(Protocol):
    async def save_draft(self, draft_json: dict) -> None: ...

    async def get_draft(self, draft_id: str) -> dict | None: ...


class MemoryDraftStore:
    """Used when PostgreSQL storage is disabled (CLI / tests)."""

    def __init__(self) -> None:
        self._drafts: dict[str, dict] = {}

    async def save_draft(self, draft_json: dict) -> None:
        self._drafts[draft_json["draft_id"]] = draft_json

    async def get_draft(self, draft_id: str) -> dict | None:
        return self._drafts.get(draft_id)


class AudioService:
    def __init__(self, settings: Settings, store: AudioStore, runner: TranscriptionRunner | None,
                 drafts: DraftStore, audit_service: AuditService) -> None:
        self.settings = settings
        self.store = store
        self.runner = runner
        self.drafts = drafts
        self.audit_service = audit_service

    @property
    def transcriber_name(self) -> str | None:
        return self.runner.transcriber.name if self.runner else None

    async def transcribe_upload(self, data: bytes, filename: str) -> TranscriptDraft:
        s = self.settings
        info = await asyncio.to_thread(
            validate_audio, data, filename, allowed_formats=s.audio_formats, max_mb=s.max_audio_mb,
            max_seconds=s.max_audio_seconds, min_seconds=s.min_audio_seconds)
        if self.runner is None:
            # Checked before saving: a recording we can't use is not kept.
            raise TranscriptionUnavailable(
                "speech-to-text is not configured (set OPENAI_API_KEY, or WHISPER_MODE=local)")
        ref = await asyncio.to_thread(self.store.save, data, info.format)
        try:
            result = await self.runner.run(self.store.path_for(ref), info)
            draft = build_draft(result, info, ref, filename, s.low_confidence_threshold)
        except TranscriptionFailed as exc:
            # Keep a record of the failed attempt; it can never be audited.
            failed = TranscriptDraft(status="failed", audio_ref=ref, original_filename=filename or "recording",
                                     format=info.format, size_bytes=info.size_bytes,
                                     duration_s=info.duration_s, error=str(exc))
            await self.drafts.save_draft(failed.model_dump(mode="json"))
            raise
        await self.drafts.save_draft(draft.model_dump(mode="json"))
        return draft

    async def get_draft(self, draft_id: str) -> TranscriptDraft:
        raw = await self.drafts.get_draft(draft_id)
        if raw is None:
            raise DraftNotFound(f"transcript draft '{draft_id}' not found")
        return TranscriptDraft.model_validate(raw)

    async def audit_review(self, draft_id: str, review: AudioAuditRequest, *, replace: bool = False
                           ) -> tuple[Conversation, AuditResult, StorageStatus, list[str]]:
        draft = await self.get_draft(draft_id)
        if not self.store.exists(draft.audio_ref):
            raise TranscriptionFailed("the original recording for this draft is missing", kind="audio_missing")
        record, warnings = conversation_record_from_review(draft, review)
        try:
            norm = normalize_record(record, InputSource.AUDIO)
        except NormalizationError as exc:
            raise TranscriptionFailed("reviewed transcript is invalid: " + "; ".join(exc.errors),
                                      kind="invalid_review") from None
        audit, storage = await self.audit_service.process(norm.conversation, replace=replace)
        return norm.conversation, audit, storage, warnings + norm.warnings


def build_audio_service(settings: Settings, audit_service: AuditService, drafts: Any | None) -> AudioService:
    from src.transcription.whisper import build_transcriber

    transcriber = build_transcriber(settings)
    runner = (TranscriptionRunner(transcriber, timeout_s=settings.whisper_timeout_s,
                                  max_retries=settings.whisper_max_retries)
              if transcriber else None)
    return AudioService(settings, AudioStore(settings.audio_storage_dir), runner,
                        drafts or MemoryDraftStore(), audit_service)
