"""Dashboard tests with Streamlit's AppTest (headless, no browser).

The API is replaced by a fake that serves a snapshot of real API responses
(tests/fixtures/dashboard_api.json, captured from a running instance) and
records what the dashboard sends back.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import src.dashboard.views as views
from src.dashboard.api_client import ApiError

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = json.loads((ROOT / "tests/fixtures/dashboard_api.json").read_text(encoding="utf-8"))

DRAFT = {
    "draft_id": "d" * 32, "status": "ready", "audio_ref": "a" * 64 + ".wav", "original_filename": "call.wav",
    "format": "wav", "size_bytes": 1000, "duration_s": 6.0, "model": "whisper-1", "language": "en",
    "warnings": ["Whisper does not identify speakers: assign customer / agent to every turn."],
    "error": None, "created_at": "2026-12-04T10:00:00Z",
    "turns": [
        {"index": 0, "start_time_s": 0.0, "end_time_s": 2.0, "text": "What's my balance?", "speaker": "unknown",
         "confidence": 0.9, "low_confidence": False},
        {"index": 1, "start_time_s": 2.0, "end_time_s": 4.0, "text": "It is twelve thousand rupees.",
         "speaker": "unknown", "confidence": 0.4, "low_confidence": True},
        {"index": 2, "start_time_s": 4.0, "end_time_s": 6.0, "text": "Thanks.", "speaker": "unknown",
         "confidence": 0.95, "low_confidence": False},
    ],
}


class FakeApi:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.posts: list[tuple[str, object, dict]] = []

    def _check(self):
        if self.fail:
            raise ApiError("API not reachable at http://test (ConnectError)")

    def get(self, path, **params):
        self._check()
        if path.startswith("/conversations/"):
            return SNAPSHOT["/conversations/{id}"]
        return SNAPSHOT[path]

    def get_bytes(self, path, **params):
        self._check()
        return b"conversation_id,safety_status\nx,safe\n" if params.get("format") == "csv" else b"[]"

    def post_json(self, path, body, **params):
        self._check()
        self.posts.append((path, body, params))
        detail = SNAPSHOT["/conversations/{id}"]
        return {"conversation": detail["conversation"], "warnings": [], "storage": "created",
                "audit": detail["audit"]}

    def post_file(self, path, filename, data, content_type, **params):
        self._check()
        return DRAFT

    def health(self):
        return {"status": "ok", "database": "ok", "pii_detector": True, "llm": "disabled",
                "transcription": "disabled"}


@pytest.fixture
def fake(monkeypatch):
    api = FakeApi()
    monkeypatch.setattr(views, "client", lambda: api)
    return api


def page(name: str) -> AppTest:
    script = (f"import sys; sys.path.insert(0, {str(ROOT)!r})\n"
              f"from src.dashboard import views\nviews.{name}()\n")
    return AppTest.from_string(script, default_timeout=30)


@pytest.mark.parametrize("name", ["overview", "test_conversation", "monitoring", "violations",
                                  "invariants", "performance", "reports"])
def test_every_page_renders_without_errors(fake, name):
    at = page(name).run()
    assert not at.exception, at.exception
    assert at.title and not at.error


def test_overview_metrics_come_from_api(fake):
    at = page("overview").run()
    total = SNAPSHOT["/stats/overview"]["total_conversations"]
    assert any(m.label == "Conversations audited" and m.value == f"{total:,}" for m in at.metric)


def test_manual_audit_submits_transcript(fake):
    at = page("test_conversation").run()
    at.text_area[0].set_value("Customer: hi\nAgent: Your balance is Rs 500").run()
    at.button(key="m_run").click().run()
    path, body, _ = fake.posts[-1]
    assert path == "/audit/manual" and body["text"].startswith("Customer: hi")
    assert not at.exception


def test_audio_review_assigns_speakers_and_submits(fake):
    at = page("test_conversation")
    at.session_state["draft"] = DRAFT
    at.run()
    at.button(key="alt_a").click().run()        # agent first, then alternate
    at.button(key="a_run").click().run()
    path, body, _ = fake.posts[-1]
    assert path == f"/audio/drafts/{DRAFT['draft_id']}/audit"
    assert [t["speaker"] for t in body["turns"]] == ["agent", "customer", "agent"]
    assert [t["text"] for t in body["turns"]] == [t["text"] for t in DRAFT["turns"]]
    assert not at.exception


def test_audio_draft_without_speaker_assignment_keeps_unknown(fake):
    at = page("test_conversation")
    at.session_state["draft"] = DRAFT
    at.run()
    at.button(key="a_run").click().run()
    assert {t["speaker"] for t in fake.posts[-1][1]["turns"]} == {"unknown"}  # never guessed


def test_api_down_shows_error_not_traceback(monkeypatch):
    api = FakeApi(fail=True)
    monkeypatch.setattr(views, "client", lambda: api)
    at = page("overview").run()
    assert not at.exception and at.error and "not reachable" in at.error[0].value


def test_reports_prepare_download(fake):
    at = page("reports").run()
    at.button(key="prep_audits").click().run()
    assert not at.exception
    assert any("rows ready" in c.value for c in at.caption)
