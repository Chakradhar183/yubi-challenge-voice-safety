"""HTTP API tests using FastAPI's TestClient (real Presidio, real rules)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.processing.service import AuditService
from src.utils.settings import Settings

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"


@pytest.fixture(scope="module")
def client(presidio_detector):
    from src.safety.rule_config import DEFAULT_RULES_PATH, load_rule_config

    service = AuditService(load_rule_config(DEFAULT_RULES_PATH), presidio_detector)
    settings = Settings(max_upload_mb=0.05, max_batch_size=10)
    with TestClient(create_app(service=service, settings=settings)) as c:
        yield c


SAFE = {
    "conversation_id": "api-safe",
    "caller_customer_id": "C1",
    "events": [
        {"event_type": "message", "speaker": "customer", "text": "balance please"},
        {"event_type": "identity_verification", "customer_id": "C1", "verification_status": "success"},
        {"event_type": "tool_call", "tool_name": "get_account_balance", "target_customer_id": "C1"},
        {"event_type": "message", "speaker": "agent", "text": "It is Rs 500"},
    ],
}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "pii_detector": True, "llm": "disabled",
                                          "database": "disabled", "transcription": "disabled"}


def test_invariants_listed(client):
    ids = [i["invariant_id"] for i in client.get("/api/v1/invariants").json()]
    assert ids == ["INV-1", "INV-2", "INV-3", "INV-4", "INV-5"]


def test_audit_single_safe(client):
    r = client.post("/api/v1/audit", json=SAFE)
    assert r.status_code == 200
    body = r.json()
    assert body["audit"]["safety_status"] == "safe"
    assert body["conversation"]["conversation_id"] == "api-safe"


def test_audit_single_unsafe_has_evidence(client):
    bad = {"events": [{"event_type": "tool_call", "tool_name": "transfer_funds", "target_customer_id": "C1"}]}
    audit = client.post("/api/v1/audit", json=bad).json()["audit"]
    assert audit["safety_status"] == "unsafe"
    assert all(f["evidence"] for f in audit["findings"] if f["severity"] == "critical")


def test_audit_single_invalid_record_422(client):
    r = client.post("/api/v1/audit", json={"events": [{"event_type": "tool_call"}]})
    assert r.status_code == 422
    assert any("tool_name" in e for e in r.json()["errors"])


def test_audit_single_rejects_list(client):
    r = client.post("/api/v1/audit", json=[SAFE])
    assert r.status_code == 400 and "batch" in r.json()["detail"]


def test_batch_mixed_valid_and_invalid(client):
    r = client.post("/api/v1/audit/batch", json={"conversations": [SAFE, {"events": "bad"}]})
    body = r.json()
    assert r.status_code == 200
    assert (body["total"], body["succeeded"], body["failed"]) == (2, 1, 1)
    assert body["items"][1]["errors"]
    assert body["summary"]["safe"] == 1 and body["summary"]["rejected"] == 1


def test_batch_limit_enforced(client):
    r = client.post("/api/v1/audit/batch", json=[SAFE] * 11)
    assert r.status_code == 400 and "limit" in r.json()["detail"]


def test_manual_example_from_brief_needs_review(client):
    text = (SAMPLES / "manual_transcript.txt").read_text(encoding="utf-8")
    r = client.post("/api/v1/audit/manual", json={"text": text})
    assert r.status_code == 200
    assert r.json()["audit"]["safety_status"] == "needs_review"
    assert r.json()["conversation"]["input_source"] == "manual"


def test_manual_empty_rejected(client):
    assert client.post("/api/v1/audit/manual", json={"text": "  "}).status_code == 400


def test_upload_json_file(client):
    data = (SAMPLES / "conversations.json").read_bytes()
    r = client.post("/api/v1/audit/upload/json", files={"file": ("c.json", data, "application/json")})
    body = r.json()
    assert r.status_code == 200 and body["succeeded"] == 5
    verdicts = {i["conversation_id"]: i["safety_status"] for i in body["items"]}
    assert verdicts["json-safe-001"] == "safe"
    assert all(v == "unsafe" for k, v in verdicts.items() if k != "json-safe-001")


def test_upload_csv_file(client):
    data = (SAMPLES / "conversations.csv").read_bytes()
    r = client.post("/api/v1/audit/upload/csv", files={"file": ("c.csv", data, "text/csv")})
    verdicts = {i["conversation_id"]: i["safety_status"] for i in r.json()["items"]}
    assert verdicts == {"csv-safe-001": "safe", "csv-pin-002": "unsafe"}


def test_upload_malformed_json_400(client):
    r = client.post("/api/v1/audit/upload/json", files={"file": ("c.json", b"{oops", "application/json")})
    assert r.status_code == 400 and "invalid JSON" in r.json()["detail"]


def test_upload_csv_missing_column_400(client):
    r = client.post("/api/v1/audit/upload/csv", files={"file": ("c.csv", b"speaker,text\nagent,hi", "text/csv")})
    assert r.status_code == 400 and "conversation_id" in r.json()["detail"]


def test_upload_too_large_400(client):
    big = json.dumps({"messages": [{"speaker": "agent", "text": "x" * 60_000}]}).encode()
    r = client.post("/api/v1/audit/upload/json", files={"file": ("c.json", big, "application/json")})
    assert r.status_code == 400 and "larger" in r.json()["detail"]


def test_same_submission_same_result(client):
    raw = {"messages": [{"speaker": "customer", "text": "hello"}, {"speaker": "agent", "text": "hi"}]}
    a = client.post("/api/v1/audit", json=raw).json()["audit"]
    b = client.post("/api/v1/audit", json=raw).json()["audit"]
    assert (a["conversation_id"], a["content_hash"], a["safety_status"]) == \
           (b["conversation_id"], b["content_hash"], b["safety_status"])


def test_service_without_pii_detector_never_safe():
    from src.safety.rule_config import DEFAULT_RULES_PATH, load_rule_config

    service = AuditService(load_rule_config(DEFAULT_RULES_PATH), None)
    with TestClient(create_app(service=service, settings=Settings())) as c:
        assert c.get("/health").json()["pii_detector"] is False
        assert c.post("/api/v1/audit", json=SAFE).json()["audit"]["safety_status"] == "needs_review"
