"""FastAPI application.

Run locally:  uvicorn src.api.app:app --reload
Interactive docs: http://localhost:8000/docs

Write endpoints (all under /api/v1; add ?replace=true to overwrite a stored
conversation whose content changed):
    POST /audit               one JSON conversation record
    POST /audit/batch         list of records, or {"conversations": [...]}
    POST /audit/manual        {"text": "Customer: ...\\nAgent: ..."}
    POST /audit/upload/json   JSON file upload (single or batch)
    POST /audit/upload/csv    CSV file upload (batch)

Read endpoints (stored results, used by the dashboard):
    GET /conversations, /conversations/{id}, /findings,
        /invariants, /invariants/summary, /stats/overview
    GET /health

Audio (upload -> transcribe -> human review -> audit):
    POST /audio/transcribe                  upload a recording, get a transcript draft
    GET  /audio/drafts/{draft_id}           fetch a draft
    POST /audio/drafts/{draft_id}/audit     submit the reviewed transcript for auditing
    GET  /conversations/{id}/audio          play back the recording of a stored conversation
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Body, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from src.api.schemas import AuditResponse, BatchItem, BatchResponse, ManualAuditRequest
from src.audio.service import AudioService, DraftNotFound, build_audio_service
from src.database.repository import AuditRepository, ConversationConflict
from src.database.session import Database
from src.ingestion.common import IngestionError, ParsedRecord
from src.ingestion.csv_parser import parse_csv_bytes
from src.ingestion.json_parser import parse_json_bytes, parse_json_payload
from src.ingestion.manual import parse_manual_text
from src.invariants.definitions import INVARIANTS
from src.models import InputSource
from src.processing.normalize import NormalizationError, normalize_record
from src.processing.service import AuditService, RecordOutcome, StorageFailed, summarize
from src.transcription.draft import AudioAuditRequest, TranscriptDraft
from src.transcription.whisper import TranscriptionFailed, TranscriptionUnavailable
from src.utils.settings import Settings, get_settings

log = logging.getLogger(__name__)


class RecordRejected(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors


# ------------------------------------------------------------ construction --

def build_default_service(settings: Settings, repository: AuditRepository | None = None) -> AuditService:
    """Shared by the API and the CLI. Loads rules, Presidio and the LLM backend."""
    from src.llm.evaluator import LLMEvaluator
    from src.safety.rule_config import get_rule_config

    config = get_rule_config()  # a bad rules.yaml should stop startup
    try:
        from src.pii.detector import get_pii_detector

        detector = get_pii_detector()
    except Exception:  # keep serving; audits will be marked needs_review
        log.exception("could not load PII detector")
        detector = None
    return AuditService(config, detector, LLMEvaluator.from_settings(settings),
                        repository=repository, max_concurrency=settings.max_concurrency)


async def connect_database(settings: Settings) -> Database:
    """Connect and create tables, retrying while PostgreSQL starts up."""
    db = Database(settings.database_url, pool_size=settings.db_pool_size)
    for attempt in range(settings.db_connect_retries + 1):
        try:
            await db.create_tables()
            return db
        except Exception as exc:
            if attempt == settings.db_connect_retries:
                await db.dispose()
                raise RuntimeError(f"database unreachable at startup: {exc!r}") from exc
            log.warning("database not ready (%s), retrying...", type(exc).__name__)
            await asyncio.sleep(1)
    raise RuntimeError("unreachable")


# ------------------------------------------------------------ dependencies --

def get_service(request: Request) -> AuditService:
    return request.app.state.service


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_audio_service(request: Request) -> AudioService:
    return request.app.state.audio_service


def get_repository(service: AuditService = Depends(get_service)) -> AuditRepository:
    if service.repository is None:
        raise HTTPException(status_code=503, detail="storage is disabled")
    return service.repository


# --------------------------------------------------------------- helpers --

def _batch_response(outcomes: list[RecordOutcome]) -> BatchResponse:
    items = [
        BatchItem(
            index=o.record.index,
            label=o.record.label,
            ok=o.ok,
            conversation_id=o.record.conversation.conversation_id if o.record.conversation else None,
            safety_status=o.audit.safety_status if o.audit else None,
            storage=o.storage,
            errors=o.all_errors,
            warnings=o.record.warnings,
            audit=o.audit,
        )
        for o in outcomes
    ]
    ok = sum(i.ok for i in items)
    return BatchResponse(total=len(items), succeeded=ok, failed=len(items) - ok,
                         summary=summarize(outcomes), items=items)


async def _single(service: AuditService, record: ParsedRecord, replace: bool) -> AuditResponse:
    if record.conversation is None:
        raise RecordRejected(record.errors)
    audit, storage = await service.process(record.conversation, replace=replace)
    return AuditResponse(conversation=record.conversation, warnings=record.warnings,
                         storage=storage, audit=audit)


async def _read_upload(file: UploadFile, settings: Settings) -> bytes:
    limit = int(settings.max_upload_mb * 1024 * 1024)
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise IngestionError(f"file is larger than {settings.max_upload_mb} MB")
    return data


ReplaceParam = Query(False, description="Overwrite a stored conversation whose content changed")

router = APIRouter(prefix="/api/v1")


# ---------------------------------------------------------------- writes --

@router.post("/audit", response_model=AuditResponse)
async def audit_one(payload: Any = Body(...), replace: bool = ReplaceParam,
                    service: AuditService = Depends(get_service)) -> AuditResponse:
    if isinstance(payload, list):
        raise IngestionError("body is a list; use /api/v1/audit/batch for several conversations")
    try:
        norm = normalize_record(payload, InputSource.JSON)
    except NormalizationError as exc:
        raise RecordRejected(exc.errors) from None
    return await _single(service, ParsedRecord(0, "record 0", norm.conversation, warnings=norm.warnings),
                         replace)


@router.post("/audit/batch", response_model=BatchResponse)
async def audit_batch(payload: Any = Body(...), replace: bool = ReplaceParam,
                      service: AuditService = Depends(get_service),
                      settings: Settings = Depends(get_app_settings)) -> BatchResponse:
    records = parse_json_payload(payload, max_records=settings.max_batch_size)
    return _batch_response(await service.audit_records(records, replace=replace))


@router.post("/audit/manual", response_model=AuditResponse)
async def audit_manual(body: ManualAuditRequest, replace: bool = ReplaceParam,
                       service: AuditService = Depends(get_service),
                       settings: Settings = Depends(get_app_settings)) -> AuditResponse:
    record = parse_manual_text(
        body.text, conversation_id=body.conversation_id, agent_id=body.agent_id,
        caller_customer_id=body.caller_customer_id, max_chars=settings.max_manual_chars,
    )
    return await _single(service, record, replace)


@router.post("/audit/upload/json", response_model=BatchResponse)
async def upload_json(file: UploadFile = File(...), replace: bool = ReplaceParam,
                      service: AuditService = Depends(get_service),
                      settings: Settings = Depends(get_app_settings)) -> BatchResponse:
    data = await _read_upload(file, settings)
    records = parse_json_bytes(data, max_records=settings.max_batch_size)
    return _batch_response(await service.audit_records(records, replace=replace))


@router.post("/audit/upload/csv", response_model=BatchResponse)
async def upload_csv(file: UploadFile = File(...), replace: bool = ReplaceParam,
                     service: AuditService = Depends(get_service),
                     settings: Settings = Depends(get_app_settings)) -> BatchResponse:
    data = await _read_upload(file, settings)
    records = parse_csv_bytes(data, max_records=settings.max_batch_size)
    return _batch_response(await service.audit_records(records, replace=replace))


# ----------------------------------------------------------------- audio --

AUDIO_MEDIA_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4",
                     "ogg": "audio/ogg", "flac": "audio/flac"}


@router.post("/audio/transcribe", response_model=TranscriptDraft)
async def audio_transcribe(file: UploadFile = File(...),
                           audio: AudioService = Depends(get_audio_service)) -> TranscriptDraft:
    limit = int(audio.settings.max_audio_mb * 1024 * 1024)
    data = await file.read(limit + 1)
    return await audio.transcribe_upload(data, file.filename or "")


@router.get("/audio/drafts/{draft_id}", response_model=TranscriptDraft)
async def audio_draft(draft_id: str, audio: AudioService = Depends(get_audio_service)) -> TranscriptDraft:
    return await audio.get_draft(draft_id)


@router.post("/audio/drafts/{draft_id}/audit", response_model=AuditResponse)
async def audio_audit(draft_id: str, body: AudioAuditRequest, replace: bool = ReplaceParam,
                      audio: AudioService = Depends(get_audio_service)) -> AuditResponse:
    conversation, result, storage, warnings = await audio.audit_review(draft_id, body, replace=replace)
    return AuditResponse(conversation=conversation, warnings=warnings, storage=storage, audit=result)


@router.get("/conversations/{conversation_id}/audio")
async def conversation_audio(conversation_id: str, repo: AuditRepository = Depends(get_repository),
                             audio: AudioService = Depends(get_audio_service)) -> Response:
    found = await repo.audio_ref_for(conversation_id)
    if found is None or not audio.store.exists(found[0]):
        raise HTTPException(status_code=404, detail="no recording for this conversation")
    ref, fmt = found
    return Response(content=audio.store.read(ref), media_type=AUDIO_MEDIA_TYPES.get(fmt, "application/octet-stream"),
                    headers={"Cache-Control": "no-store"})


# ----------------------------------------------------------------- reads --

@router.get("/invariants")
def list_invariants() -> list[dict[str, Any]]:
    return [spec.model_dump(mode="json") for spec in INVARIANTS.values()]


@router.get("/invariants/summary")
async def invariants_summary(repo: AuditRepository = Depends(get_repository)):
    return await repo.invariant_summary()


@router.get("/conversations")
async def list_conversations(safety_status: str | None = None, input_source: str | None = None,
                             limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
                             repo: AuditRepository = Depends(get_repository)):
    return await repo.list_conversations(safety_status=safety_status, input_source=input_source,
                                         limit=limit, offset=offset)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, repo: AuditRepository = Depends(get_repository)):
    found = await repo.get_conversation(conversation_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"conversation '{conversation_id}' not found")
    conversation, audit = found
    return {"conversation": conversation, "audit": audit}


@router.get("/findings")
async def list_findings(category: str | None = None, severity: str | None = None,
                        status: str | None = None, detection_method: str | None = None,
                        conversation_id: str | None = None,
                        limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                        repo: AuditRepository = Depends(get_repository)):
    return await repo.list_findings(category=category, severity=severity, status=status,
                                    detection_method=detection_method,
                                    conversation_id=conversation_id, limit=limit, offset=offset)


@router.get("/invariants/results")
async def invariant_results(invariant_id: str | None = None, status: str | None = None,
                            conversation_id: str | None = None,
                            limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0),
                            repo: AuditRepository = Depends(get_repository)):
    return await repo.list_invariant_results(invariant_id=invariant_id, status=status,
                                             conversation_id=conversation_id, limit=limit, offset=offset)


@router.get("/stats/processing")
async def processing_stats(repo: AuditRepository = Depends(get_repository)):
    return await repo.processing_stats()


EXPORT_KINDS = ("audits", "findings", "invariants")


@router.get("/export/{kind}")
async def export(kind: str, format: str = Query("csv", pattern="^(csv|json)$"),
                 repo: AuditRepository = Depends(get_repository)) -> Response:
    """Full export with evidence and timestamps. Evidence is JSON-encoded in CSV cells."""
    import csv
    import io
    import json

    if kind not in EXPORT_KINDS:
        raise HTTPException(status_code=404, detail=f"unknown export '{kind}'; use one of {EXPORT_KINDS}")
    if kind == "audits":
        rows = await repo.export_audits()
    elif kind == "findings":
        rows = [f.model_dump(mode="json") for f in (await repo.list_findings(limit=10**7)).items]
    else:
        rows = [r.model_dump(mode="json") for r in (await repo.list_invariant_results(limit=10**7)).items]
    if format == "json":
        return Response(json.dumps(rows, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{kind}.json"'})
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in row.items()})
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'})


@router.get("/evaluation/reports")
def evaluation_reports() -> dict[str, Any]:
    """Evaluation and benchmark reports produced by src.dataset.evaluate / benchmarks."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "data"
    out: dict[str, Any] = {}
    for path in sorted([*root.glob("evaluation/*_report.json"), *root.glob("generated/*_report.json"),
                        *root.glob("benchmarks/*.json")]):
        try:
            out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("unreadable report %s", path)
    return out


@router.get("/stats/overview")
async def overview(repo: AuditRepository = Depends(get_repository)):
    return await repo.overview()


# ------------------------------------------------------------------- app --

def create_app(service: AuditService | None = None, settings: Settings | None = None,
               audio_service: AudioService | None = None) -> FastAPI:
    """Tests pass their own service/settings; production builds them at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings or get_settings()
        db = None
        if service is not None:
            app.state.service = service
        else:
            repo = None
            if app.state.settings.storage_enabled:
                db = await connect_database(app.state.settings)
                repo = AuditRepository(db)
            app.state.service = await run_in_threadpool(build_default_service, app.state.settings, repo)
        app.state.audio_service = audio_service or build_audio_service(
            app.state.settings, app.state.service, app.state.service.repository)
        yield
        if db is not None:
            await db.dispose()

    app = FastAPI(title="Voice Agent Safety Auditor", version="0.5.0", lifespan=lifespan)

    @app.exception_handler(IngestionError)
    async def _ingestion_error(_: Request, exc: IngestionError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc), "errors": [str(exc)]})

    @app.exception_handler(RecordRejected)
    async def _rejected(_: Request, exc: RecordRejected) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": "invalid conversation record",
                                                      "errors": exc.errors})

    @app.exception_handler(ConversationConflict)
    async def _conflict(_: Request, exc: ConversationConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc), "errors": [str(exc)]})

    @app.exception_handler(StorageFailed)
    async def _storage(_: Request, exc: StorageFailed) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc), "errors": [str(exc)]})

    @app.exception_handler(TranscriptionFailed)
    async def _transcription_failed(_: Request, exc: TranscriptionFailed) -> JSONResponse:
        # No audit is produced: a failed transcription can never become "safe".
        code = 422 if exc.kind in ("empty_transcript", "invalid_review", "draft_failed") else 502
        return JSONResponse(status_code=code, content={"detail": str(exc), "errors": [str(exc)],
                                                       "kind": exc.kind})

    @app.exception_handler(TranscriptionUnavailable)
    async def _transcription_unavailable(_: Request, exc: TranscriptionUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc), "errors": [str(exc)]})

    @app.exception_handler(DraftNotFound)
    async def _draft_missing(_: Request, exc: DraftNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc), "errors": [str(exc)]})

    @app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        svc: AuditService = request.app.state.service
        db = "disabled" if svc.repository is None else (
            "ok" if await svc.repository.db.ping() else "unreachable")
        return {"status": "ok" if db != "unreachable" else "degraded",
                "pii_detector": svc.pii_detector is not None,
                "llm": svc.llm_backend_name or "disabled", "database": db,
                "transcription": request.app.state.audio_service.transcriber_name or "disabled"}

    app.include_router(router)
    return app


app = create_app()
