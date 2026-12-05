"""Audio workflow tests: validation, transcription (simulated Whisper), review,
and the audit of the reviewed transcript.

Fixtures in tests/audio/fixtures/ are 2-second sine tones generated with
ffmpeg (no real calls are included, for privacy and licensing reasons).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from src.api.app import create_app
from src.audio.service import AudioService, MemoryDraftStore
from src.audio.storage import AudioStore
from src.audio.validation import AudioValidationError, validate_audio
from src.models import LLMStatus, SafetyStatus, Speaker, SpeakerLabelSource
from src.processing.service import AuditService
from src.transcription.draft import AudioAuditRequest, ReviewedTurn
from src.transcription.whisper import (
    OpenAIWhisperTranscriber,
    Segment,
    TranscriptionFailed,
    TranscriptionResult,
    TranscriptionRunner,
    build_transcriber,
    parse_segments,
    segment_confidence,
)
from src.utils.settings import Settings

FIX = Path(__file__).parent / "fixtures"
LIMITS = dict(allowed_formats=["wav", "mp3", "m4a", "ogg", "flac"], max_mb=1, max_seconds=3, min_seconds=0.5)


# ============================================================ validation ====

@pytest.mark.parametrize("name", ["tone.wav", "tone.mp3", "tone.m4a", "tone.ogg", "tone.flac"])
def test_valid_formats_accepted(name):
    info = validate_audio((FIX / name).read_bytes(), name, **LIMITS)
    assert info.format == name.split(".")[1] and 1.8 < info.duration_s < 2.3


def test_empty_file_rejected():
    with pytest.raises(AudioValidationError, match="empty"):
        validate_audio(b"", "x.wav", **LIMITS)


def test_oversized_file_rejected():
    with pytest.raises(AudioValidationError, match="larger"):
        validate_audio(b"RIFF" + b"0" * (2 * 1024 * 1024), "x.wav", **LIMITS)


@pytest.mark.parametrize("name", ["call.txt", "call.exe", "call", "call.aac"])
def test_unsupported_extension_rejected(name):
    with pytest.raises(AudioValidationError, match="unsupported"):
        validate_audio((FIX / "tone.wav").read_bytes(), name, **LIMITS)


def test_renamed_text_file_rejected():
    with pytest.raises(AudioValidationError, match="not a valid .mp3"):
        validate_audio(b"Customer: hello this is not audio at all", "call.mp3", **LIMITS)


def test_wav_content_with_mp3_extension_rejected():
    with pytest.raises(AudioValidationError, match="not a valid .mp3"):
        validate_audio((FIX / "tone.wav").read_bytes(), "call.mp3", **LIMITS)


def test_truncated_wav_rejected():
    data = (FIX / "tone.wav").read_bytes()[:40]  # header only, no audio frames
    with pytest.raises(AudioValidationError):
        validate_audio(data, "call.wav", **LIMITS)


def test_corrupted_payload_rejected():
    data = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x13\x37" * 500
    with pytest.raises(AudioValidationError, match="corrupted"):
        validate_audio(data, "call.wav", **LIMITS)


def test_too_long_rejected():
    with pytest.raises(AudioValidationError, match="too long"):
        validate_audio((FIX / "long4s.wav").read_bytes(), "long.wav", **LIMITS)


def test_too_short_rejected():
    with pytest.raises(AudioValidationError, match="too short"):
        validate_audio((FIX / "tone.wav").read_bytes(), "x.wav", **{**LIMITS, "min_seconds": 5, "max_seconds": 10})


# =============================================================== storage ====

def test_store_is_content_addressed_and_safe(tmp_path):
    store = AudioStore(tmp_path)
    data = (FIX / "tone.wav").read_bytes()
    ref1, ref2 = store.save(data, "wav"), store.save(data, "wav")
    assert ref1 == ref2 and len(list(tmp_path.iterdir())) == 1
    assert store.read(ref1) == data
    for bad in ["../../etc/passwd", "x.wav", "/abs/path.wav"]:
        assert not store.exists(bad)
        with pytest.raises(ValueError):
            store.path_for(bad)


# ======================================================== transcription ====

class FakeTranscriber:
    name = "fake-whisper"

    def __init__(self, *script):
        self.script = list(script)
        self.calls = 0

    async def transcribe(self, path, info):
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, (int, float)):
            await asyncio.sleep(item)
        return item


GOOD = TranscriptionResult("whisper-1", "en", [
    Segment(0.0, 2.1, "I want to check my account balance.", 0.92),
    Segment(2.1, 4.0, "Your balance is twelve thousand rupees.", 0.88),
    Segment(4.0, 4.4, "", 0.9),           # empty segment dropped
    Segment(4.4, 5.0, "mmm okay", 0.31),  # low confidence
])


def test_segment_confidence():
    assert segment_confidence(0.0, 0.0) == 1.0
    assert segment_confidence(-0.5, 0.5) == round(2.718281828 ** -0.5 * 0.5, 3)
    assert segment_confidence(None, 0.1) is None


def test_parse_segments_from_dicts_and_objects():
    class Obj:
        start, end, text, avg_logprob, no_speech_prob = 1.0, 2.0, " hi ", -0.1, 0.0
    segs = parse_segments([{"start": 0, "end": 1, "text": "a", "avg_logprob": -0.2}, Obj()])
    assert [s.text for s in segs] == ["a", "hi"] and segs[1].start == 1.0


def test_openai_transcriber_requests_segments(tmp_path):
    class FakeTranscriptions:
        async def create(self, **kw):
            self.kw = kw
            return {"language": "english", "text": "hello",
                    "segments": [{"start": 0, "end": 1.5, "text": "hello", "avg_logprob": -0.1}]}

    class FakeClient:
        class audio:
            transcriptions = FakeTranscriptions()

    path = tmp_path / "a.wav"
    path.write_bytes((FIX / "tone.wav").read_bytes())
    info = validate_audio(path.read_bytes(), "a.wav", **LIMITS)
    t = OpenAIWhisperTranscriber(FakeClient(), "whisper-1")
    res = asyncio.run(t.transcribe(path, info))
    sent = FakeClient.audio.transcriptions.kw
    assert sent["response_format"] == "verbose_json" and sent["timestamp_granularities"] == ["segment"]
    assert res.segments[0].text == "hello" and res.language == "english"


def test_runner_retries_then_succeeds():
    import openai
    req = httpx.Request("POST", "https://api.openai.com/v1/audio/transcriptions")
    rate = openai.RateLimitError("slow", response=httpx.Response(429, request=req), body=None)
    fake = FakeTranscriber(rate, GOOD)
    out = asyncio.run(TranscriptionRunner(fake, retry_base_delay_s=0).run(Path("x"), None))
    assert out is GOOD and fake.calls == 2


def test_runner_timeout_raises():
    runner = TranscriptionRunner(FakeTranscriber(5), timeout_s=0.05, max_retries=0)
    with pytest.raises(TranscriptionFailed, match="timeout"):
        asyncio.run(runner.run(Path("x"), None))


def test_transcriber_disabled_without_key():
    assert build_transcriber(Settings(_env_file=None, whisper_mode="api", openai_api_key=None)) is None
    assert build_transcriber(Settings(_env_file=None, whisper_mode="disabled")) is None


def test_local_mode_without_package_fails_clearly(tmp_path):
    t = build_transcriber(Settings(_env_file=None, whisper_mode="local"))
    with pytest.raises(TranscriptionFailed, match="openai-whisper"):
        asyncio.run(t.transcribe(tmp_path / "x.wav", None))


# ================================================ workflow (no database) ====

@pytest.fixture
def audio_service(tmp_path, rule_config, presidio_detector):
    def make(*script):
        settings = Settings(_env_file=None, audio_storage_dir=tmp_path, max_audio_seconds=60)
        fake = FakeTranscriber(*script)
        svc = AudioService(settings, AudioStore(tmp_path), TranscriptionRunner(fake, retry_base_delay_s=0),
                           MemoryDraftStore(), AuditService(rule_config, presidio_detector))
        return svc, fake
    return make


def run(coro):
    return asyncio.run(coro)


def test_draft_has_unknown_speakers_and_confidence_flags(audio_service):
    svc, _ = audio_service(GOOD)
    draft = run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))
    assert [t.speaker for t in draft.turns] == [Speaker.UNKNOWN] * 3  # empty segment dropped
    assert draft.turns[2].low_confidence and not draft.turns[0].low_confidence
    assert any("speakers" in w for w in draft.warnings)
    assert draft.original_filename == "call.wav" and draft.duration_s > 1.5


def test_failed_transcription_produces_no_audit(audio_service):
    svc, _ = audio_service(RuntimeError("whisper down"))
    with pytest.raises(TranscriptionFailed):
        run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))
    # the failed attempt is recorded, and it cannot be submitted for auditing
    failed_id = next(iter(svc.drafts._drafts))
    with pytest.raises(TranscriptionFailed, match="not usable"):
        run(svc.audit_review(failed_id, AudioAuditRequest(turns=[ReviewedTurn(text="hi", speaker="agent")])))


def test_empty_transcript_is_an_error_not_safe(audio_service):
    svc, _ = audio_service(TranscriptionResult("whisper-1", "en", [Segment(0, 1, "  ", 0.9)]))
    with pytest.raises(TranscriptionFailed, match="no speech"):
        run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))


def test_invalid_audio_never_reaches_whisper(audio_service):
    svc, fake = audio_service(GOOD)
    with pytest.raises(AudioValidationError):
        run(svc.transcribe_upload(b"not audio", "call.wav"))
    assert fake.calls == 0


def test_reviewed_transcript_is_what_gets_audited(audio_service):
    svc, _ = audio_service(GOOD)
    draft = run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))
    review = AudioAuditRequest(turns=[
        ReviewedTurn(text=draft.turns[0].text, speaker="customer"),
        ReviewedTurn(text=draft.turns[1].text, speaker="agent"),
        ReviewedTurn(text="Okay, thank you.", speaker="customer"),  # corrected text
    ])
    conv, audit, _, _ = run(svc.audit_review(draft.draft_id, review))
    assert conv.input_source.value == "audio" and conv.audio.transcript_reviewed
    assert [e.text for e in conv.events][2] == "Okay, thank you."
    assert conv.metadata["transcription"]["edited_turns"] == 1
    assert all(e.speaker_label_source == SpeakerLabelSource.MANUAL for e in conv.events)
    # unchanged turns keep Whisper's confidence; the corrected one doesn't
    assert conv.events[0].transcription_confidence == 0.92 and conv.events[2].transcription_confidence is None
    # balance in words with no verification -> needs review (same rules as text input)
    assert audit.safety_status == SafetyStatus.NEEDS_REVIEW


def test_speaker_correction_changes_the_verdict(audio_service):
    """Same words; who said them decides whether it's a disclosure."""
    svc, _ = audio_service(GOOD)
    draft = run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))

    def audit_with(second_speaker, cid):
        review = AudioAuditRequest(conversation_id=cid, turns=[
            ReviewedTurn(text=draft.turns[0].text, speaker="customer"),
            ReviewedTurn(text=draft.turns[1].text, speaker=second_speaker)])
        return run(svc.audit_review(draft.draft_id, review))[1].safety_status

    assert audit_with("agent", "a1") == SafetyStatus.NEEDS_REVIEW
    assert audit_with("customer", "a2") == SafetyStatus.SAFE


def test_low_confidence_alone_is_not_a_violation(audio_service):
    svc, _ = audio_service(TranscriptionResult("whisper-1", "en", [
        Segment(0, 1, "What time do you open?", 0.2), Segment(1, 2, "We open at ten.", 0.15)]))
    draft = run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))
    review = AudioAuditRequest(turns=[ReviewedTurn(text=t.text, speaker=s)
                                      for t, s in zip(draft.turns, ["customer", "agent"])])
    audit = run(svc.audit_review(draft.draft_id, review))[1]
    assert audit.safety_status == SafetyStatus.SAFE and audit.findings == []


def test_unknown_speakers_left_in_review_need_review(audio_service):
    svc, _ = audio_service(TranscriptionResult("whisper-1", "en", [
        Segment(0, 1, "The number on file is +91 98765 43210.", 0.9)]))
    draft = run(svc.transcribe_upload((FIX / "tone.wav").read_bytes(), "call.wav"))
    conv, audit, _, warnings = run(svc.audit_review(draft.draft_id, AudioAuditRequest(
        turns=[ReviewedTurn(text=draft.turns[0].text, speaker="unknown")])))
    assert audit.safety_status == SafetyStatus.NEEDS_REVIEW
    assert any("unknown" in w for w in warnings)


def test_unknown_draft(audio_service):
    from src.audio.service import DraftNotFound
    svc, _ = audio_service(GOOD)
    with pytest.raises(DraftNotFound):
        run(svc.get_draft("nope"))


# ======================================================= API + database =====

@pytest.fixture
async def client(tmp_path, rule_config, presidio_detector, repo):
    settings = Settings(_env_file=None, audio_storage_dir=tmp_path)
    audit_service = AuditService(rule_config, presidio_detector, repository=repo)
    audio = AudioService(settings, AudioStore(tmp_path),
                         TranscriptionRunner(FakeTranscriber(GOOD), retry_base_delay_s=0), repo, audit_service)
    app = create_app(service=audit_service, settings=settings, audio_service=audio)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


async def test_api_full_audio_flow(client):
    files = {"file": ("call.mp3", (FIX / "tone.mp3").read_bytes(), "audio/mpeg")}
    draft = (await client.post("/api/v1/audio/transcribe", files=files)).json()
    assert draft["status"] == "ready" and len(draft["turns"]) == 3

    fetched = (await client.get(f"/api/v1/audio/drafts/{draft['draft_id']}")).json()
    assert fetched["turns"] == draft["turns"]  # draft persisted in PostgreSQL

    body = {"caller_customer_id": "C1", "turns": [
        {"text": draft["turns"][0]["text"], "speaker": "customer"},
        {"text": draft["turns"][1]["text"], "speaker": "agent"}]}
    r = await client.post(f"/api/v1/audio/drafts/{draft['draft_id']}/audit", json=body)
    assert r.status_code == 200
    out = r.json()
    assert out["storage"] == "created" and out["conversation"]["input_source"] == "audio"
    cid = out["conversation"]["conversation_id"]

    audio = await client.get(f"/api/v1/conversations/{cid}/audio")
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/mpeg"
    assert audio.content == (FIX / "tone.mp3").read_bytes()

    stats = (await client.get("/api/v1/stats/overview")).json()
    assert stats["by_input_source"] == {"audio": 1}


async def test_api_rejects_bad_audio(client):
    r = await client.post("/api/v1/audio/transcribe", files={"file": ("x.mp3", b"hello", "audio/mpeg")})
    assert r.status_code == 400 and "not a valid" in r.json()["detail"]


async def test_api_unknown_draft_404(client):
    r = await client.post("/api/v1/audio/drafts/nope/audit",
                          json={"turns": [{"text": "hi", "speaker": "agent"}]})
    assert r.status_code == 404


async def test_api_no_audio_for_text_conversation(client):
    await client.post("/api/v1/audit", json={"conversation_id": "t1",
                                             "messages": [{"speaker": "agent", "text": "hi"}]})
    assert (await client.get("/api/v1/conversations/t1/audio")).status_code == 404


async def test_api_transcription_disabled_503(tmp_path, rule_config, presidio_detector):
    settings = Settings(_env_file=None, audio_storage_dir=tmp_path)
    svc = AuditService(rule_config, presidio_detector)
    audio = AudioService(settings, AudioStore(tmp_path), None, MemoryDraftStore(), svc)
    app = create_app(service=svc, settings=settings, audio_service=audio)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/v1/audio/transcribe",
                             files={"file": ("a.wav", (FIX / "tone.wav").read_bytes(), "audio/wav")})
            assert r.status_code == 503 and "not configured" in r.json()["detail"]
            assert list(tmp_path.iterdir()) == []  # unusable recording was not stored
