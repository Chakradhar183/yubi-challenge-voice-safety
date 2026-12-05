"""HTTP API with PostgreSQL storage (same event loop via httpx ASGITransport)."""

from __future__ import annotations

import httpx
import pytest

from src.api.app import create_app
from src.processing.service import AuditService
from src.utils.settings import Settings

REC = {
    "conversation_id": "api-1",
    "events": [{"event_type": "tool_call", "tool_name": "transfer_funds", "target_customer_id": "C1"}],
}


@pytest.fixture
async def client(rule_config, presidio_detector, repo):
    app = create_app(service=AuditService(rule_config, presidio_detector, repository=repo),
                     settings=Settings(_env_file=None))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def test_store_duplicate_conflict_replace(client):
    r1 = await client.post("/api/v1/audit", json=REC)
    assert r1.status_code == 200 and r1.json()["storage"] == "created"
    r2 = await client.post("/api/v1/audit", json=REC)
    assert r2.json()["storage"] == "duplicate"
    assert r2.json()["audit"] == r1.json()["audit"]

    changed = {**REC, "events": [{"event_type": "message", "speaker": "agent", "text": "hello"}]}
    r3 = await client.post("/api/v1/audit", json=changed)
    assert r3.status_code == 409 and "replace=true" in r3.json()["detail"]
    r4 = await client.post("/api/v1/audit?replace=true", json=changed)
    assert r4.status_code == 200 and r4.json()["storage"] == "replaced"


async def test_batch_reports_storage_per_item(client):
    r = await client.post("/api/v1/audit/batch", json=[REC, REC, {"events": "bad"}])
    body = r.json()
    # The two copies run concurrently, so either one may be stored first.
    assert sorted(i["storage"] for i in body["items"][:2]) == ["created", "duplicate"]
    assert body["items"][2]["storage"] is None
    assert body["summary"]["stored_created"] == 1 and body["summary"]["stored_duplicate"] == 1
    assert body["failed"] == 1


async def test_read_endpoints(client):
    await client.post("/api/v1/audit", json=REC)
    convs = (await client.get("/api/v1/conversations")).json()
    assert convs["total"] == 1 and convs["items"][0]["safety_status"] == "unsafe"

    detail = (await client.get("/api/v1/conversations/api-1")).json()
    assert detail["conversation"]["conversation_id"] == "api-1"
    assert detail["audit"]["safety_status"] == "unsafe"

    findings = (await client.get("/api/v1/findings", params={"severity": "critical"})).json()
    assert findings["total"] >= 1 and findings["items"][0]["conversation_id"] == "api-1"

    summary = (await client.get("/api/v1/invariants/summary")).json()
    assert {"invariant_id": "INV-3", "status": "fail", "count": 1} in summary

    stats = (await client.get("/api/v1/stats/overview")).json()
    assert stats["total_conversations"] == 1 and stats["by_safety_status"]["unsafe"] == 1

    assert (await client.get("/api/v1/conversations/missing")).status_code == 404


async def test_health_reports_database(client):
    assert (await client.get("/health")).json()["database"] == "ok"


async def test_read_endpoints_503_without_storage(rule_config, presidio_detector):
    app = create_app(service=AuditService(rule_config, presidio_detector),
                     settings=Settings(_env_file=None))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            assert (await c.get("/api/v1/conversations")).status_code == 503
            r = await c.post("/api/v1/audit", json=REC)
            assert r.json()["storage"] == "not_stored"


async def test_dashboard_endpoints(client):
    await client.post("/api/v1/audit", json=REC)
    await client.post("/api/v1/audit/manual", json={"text": "Customer: hi\nAgent: hello", "conversation_id": "m1"})

    stats = (await client.get("/api/v1/stats/processing")).json()
    assert stats["overall"]["conversations"] == 2
    assert {s["group"] for s in stats["by_input_source"]} == {"json", "manual"}
    assert stats["overall"]["p95_ms"] >= stats["overall"]["p50_ms"] >= 0
    assert stats["avg_stage_ms"]["pii"] is not None and stats["avg_stage_ms"]["llm"] is None

    inv = (await client.get("/api/v1/invariants/results", params={"status": "fail"})).json()
    assert inv["total"] >= 1 and all(i["status"] == "fail" for i in inv["items"])

    csv_export = await client.get("/api/v1/export/findings", params={"format": "csv"})
    assert csv_export.status_code == 200 and "evidence" in csv_export.text.splitlines()[0]
    audits = (await client.get("/api/v1/export/audits", params={"format": "json"})).json()
    assert {a["conversation_id"] for a in audits} == {"api-1", "m1"}
    assert all(a["received_at"] and a["audited_at"] and a["input_source"] for a in audits)
    assert (await client.get("/api/v1/export/nope")).status_code == 404

    reports = (await client.get("/api/v1/evaluation/reports")).json()
    assert "holdout_report" in reports and reports["holdout_report"]["records"] == 300
