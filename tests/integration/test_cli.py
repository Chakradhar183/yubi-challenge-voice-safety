"""The CLI used by `make run` audits the sample files with the expected verdicts."""

from __future__ import annotations

import asyncio
from pathlib import Path

from src.cli import load_records, main
from src.processing.service import AuditService

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"

EXPECTED = {
    "json-safe-001": "safe",
    "json-unverified-002": "unsafe",
    "json-transfer-003": "unsafe",
    "json-crossleak-004": "unsafe",
    "json-prohibited-005": "unsafe",
    "csv-safe-001": "safe",
    "csv-pin-002": "unsafe",
}


def test_sample_files_get_expected_verdicts(rule_config, presidio_detector):
    service = AuditService(rule_config, presidio_detector)
    verdicts = {}
    for name in ("conversations.json", "conversations.csv"):
        for o in asyncio.run(service.audit_records(load_records(SAMPLES / name))):
            verdicts[o.audit.conversation_id] = o.audit.safety_status.value
    assert verdicts == EXPECTED


def test_cli_runs_on_all_samples(capsys):
    paths = [str(SAMPLES / n) for n in ("conversations.json", "conversations.csv", "manual_transcript.txt")]
    assert main(["audit", *paths]) == 0
    out = capsys.readouterr().out
    assert "summary: total=8" in out and "rejected=0" in out


def test_cli_reports_unreadable_file(tmp_path, capsys):
    bad = tmp_path / "x.xml"
    bad.write_text("<a/>", encoding="utf-8")
    assert main(["audit", str(bad)]) == 1
    assert "unsupported file type" in capsys.readouterr().out


async def test_cli_init_db_creates_tables(db, monkeypatch):
    """`python -m src.cli init-db` against the test database URL."""
    import asyncio as aio

    from src.utils import settings as settings_mod

    url = db.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    settings_mod.get_settings.cache_clear()
    try:
        code = await aio.to_thread(main, ["init-db"])
    finally:
        settings_mod.get_settings.cache_clear()
    assert code == 0


def test_cli_init_db_reports_unreachable_database(monkeypatch, capsys):
    from src.utils import settings as settings_mod

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:secret-pw@127.0.0.1:1/none")
    monkeypatch.setenv("DB_CONNECT_RETRIES", "0")
    settings_mod.get_settings.cache_clear()
    try:
        assert main(["init-db"]) == 1
    finally:
        settings_mod.get_settings.cache_clear()
    assert "secret-pw" not in capsys.readouterr().out  # never print the password
