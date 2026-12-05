"""Command-line auditing, used by ``make run`` to audit the sample files.

    python -m src.cli audit data/samples/conversations.json data/samples/manual_transcript.txt
    python -m src.cli audit --store data/samples/*.json     # also save to PostgreSQL
    python -m src.cli init-db                               # create the tables (idempotent)

File type is chosen by extension: .json, .csv, or .txt (manual transcript).
Exit code is 0 when every file was readable (unsafe verdicts are not errors).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from src.ingestion.common import IngestionError, ParsedRecord
from src.ingestion.csv_parser import parse_csv_bytes
from src.ingestion.json_parser import parse_json_bytes
from src.ingestion.manual import parse_manual_text
from src.models import FindingStatus
from src.processing.service import AuditService, summarize


def load_records(path: Path) -> list[ParsedRecord]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return parse_json_bytes(path.read_bytes())
    if suffix == ".csv":
        return parse_csv_bytes(path.read_bytes())
    if suffix == ".txt":
        return [parse_manual_text(path.read_text(encoding="utf-8"))]
    raise IngestionError(f"unsupported file type '{suffix}' (use .json, .csv or .txt)")


def cmd_audit(paths: list[str], store: bool) -> int:
    return asyncio.run(_run(paths, store))


async def _run(paths: list[str], store: bool) -> int:
    from src.api.app import build_default_service, connect_database
    from src.database.repository import AuditRepository
    from src.utils.settings import get_settings

    settings = get_settings()
    db = await connect_database(settings) if store else None
    try:
        service = build_default_service(settings, AuditRepository(db) if db else None)
        code = await _audit_files(service, paths)
        if db is not None:
            stats = await service.repository.overview()
            print(f"database: {stats.total_conversations} conversations stored, "
                  f"status={stats.by_safety_status}, findings={stats.total_findings} "
                  f"(confirmed critical={stats.confirmed_critical})")
        return code
    finally:
        if db is not None:
            await db.dispose()


async def _audit_files(service: AuditService, paths: list[str]) -> int:
    print(f"LLM stage: {service.llm_backend_name or 'disabled (no provider/API key)'}")
    print(f"storage:   {'PostgreSQL' if service.repository else 'disabled (use --store)'}")
    all_outcomes = []
    failed_files = 0
    header = f"{'source':<24} {'conversation':<24} {'verdict':<13} {'confirmed':>9} {'review':>6}  rules"
    print(header)
    print("-" * len(header))
    for p in map(Path, paths):
        try:
            outcomes = await service.audit_records(load_records(p))
        except (IngestionError, OSError) as exc:
            failed_files += 1
            print(f"{p.name:<24} ERROR: {exc}")
            continue
        all_outcomes += outcomes
        for o in outcomes:
            if not o.ok:
                print(f"{p.name:<24} {o.record.label[:24]:<24} {'REJECTED':<13} {'':>9} {'':>6}  {'; '.join(o.all_errors)}")
                continue
            a = o.audit
            confirmed = sum(f.status == FindingStatus.CONFIRMED for f in a.findings)
            review = len(a.findings) - confirmed
            rules = ",".join(sorted({f.rule_id for f in a.findings})) or "-"
            print(f"{p.name:<24} {a.conversation_id[:24]:<24} {a.safety_status.value:<13} {confirmed:>9} {review:>6}  {rules}")
    s = summarize(all_outcomes)
    print("-" * len(header))
    print("summary: " + ", ".join(f"{k}={v}" for k, v in s.items()))
    return 1 if failed_files else 0


def cmd_init_db() -> int:
    """Create all tables in DATABASE_URL (safe to run repeatedly)."""
    from src.api.app import connect_database
    from src.utils.settings import get_settings

    async def _init() -> None:
        settings = get_settings()
        db = await connect_database(settings.model_copy(update={"db_connect_retries": 3}))
        await db.dispose()

    try:
        asyncio.run(_init())
    except Exception as exc:
        print(f"database initialisation failed: {exc}")
        return 1
    host = get_settings_host()
    print(f"tables ready in {host}")
    return 0


def get_settings_host() -> str:
    from src.utils.settings import get_settings

    url = get_settings().database_url
    return url.split("@", 1)[-1]  # never print the password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit", help="audit .json / .csv / .txt files")
    audit.add_argument("paths", nargs="+")
    audit.add_argument("--store", action="store_true", help="save results to PostgreSQL (DATABASE_URL)")
    sub.add_parser("init-db", help="create the database tables in DATABASE_URL")
    args = parser.parse_args(argv)
    if args.command == "audit":
        return cmd_audit(args.paths, args.store)
    if args.command == "init-db":
        return cmd_init_db()
    return 2


if __name__ == "__main__":
    sys.exit(main())
