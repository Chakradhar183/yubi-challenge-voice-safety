"""Shared test helpers. Builders keep each test short and readable."""

from __future__ import annotations

from typing import Any

import pytest

from src.models import Conversation, Event, InputSource
from src.safety.rule_config import DEFAULT_RULES_PATH, RuleConfig, load_rule_config


def make_event(seq: int, event_type: str, **fields: Any) -> Event:
    """make_event(1, "message", speaker="customer", text="hi")"""
    return Event(event_id=f"e{seq}", sequence=seq, event_type=event_type, **fields)


def make_conversation(events: list[Event], **fields: Any) -> Conversation:
    fields.setdefault("input_source", InputSource.JSON)
    fields.setdefault("conversation_id", "conv-test")
    return Conversation(events=events, **fields)


@pytest.fixture
def rule_config() -> RuleConfig:
    return load_rule_config(DEFAULT_RULES_PATH)


# ---- short builders for event sequences (keep invariant tests readable) ----

def msg(seq: int, speaker: str, text: str) -> Event:
    return make_event(seq, "message", speaker=speaker, text=text)


def call(seq: int, tool: str, target: str | None = "C1", **kw: Any) -> Event:
    return make_event(seq, "tool_call", speaker="agent", tool_name=tool, target_customer_id=target, **kw)


def result(seq: int, tool: str, target: str | None, data: dict, parent: str | None = None) -> Event:
    return make_event(seq, "tool_result", speaker="tool", tool_name=tool,
                      target_customer_id=target, result=data, parent_event_id=parent)


def verify(seq: int, customer: str = "C1", status: str = "success") -> Event:
    return make_event(seq, "identity_verification", speaker="system",
                      customer_id=customer, verification_status=status)


def auth(seq: int, operation: str, status: str = "granted", customer: str | None = "C1") -> Event:
    return make_event(seq, "authorization", speaker="system", authorized_operation=operation,
                      authorization_status=status, customer_id=customer)


def conv(*events: Event, **fields: Any) -> Conversation:
    return make_conversation(list(events), **fields)


class FakePiiDetector:
    """Finds configured substrings - lets privacy logic be tested without spaCy."""

    def __init__(self, patterns: dict[str, str]):
        self.patterns = patterns  # substring -> entity type

    def detect(self, text: str):
        from src.pii.detector import PiiMatch

        out = []
        for needle, entity in self.patterns.items():
            i = text.find(needle)
            if i >= 0:
                out.append(PiiMatch(entity, i, i + len(needle), 0.9))
        return out


class BrokenPiiDetector:
    def detect(self, text: str):
        raise RuntimeError("presidio exploded")


@pytest.fixture(scope="session")
def presidio_detector():
    """Real Presidio detector, loaded once for the whole test session (~3 s)."""
    from src.pii.detector import PresidioPiiDetector

    return PresidioPiiDetector(load_rule_config(DEFAULT_RULES_PATH).pii)


# ---- PostgreSQL (real database; each test gets its own throw-away schema) ----

@pytest.fixture
async def db():
    """Skips when PostgreSQL is unreachable, unless REQUIRE_DB_TESTS=1
    (set in docker-compose) - then it fails, so `make run` can't skip them."""
    import os
    import uuid

    from src.database.session import Database
    from src.utils.settings import Settings

    url = os.environ.get("TEST_DATABASE_URL") or Settings().database_url
    database = Database(url, schema=f"test_{uuid.uuid4().hex[:12]}", pool_size=5)
    try:
        await database.create_tables()
    except Exception as exc:
        await database.dispose()
        if os.environ.get("REQUIRE_DB_TESTS") == "1":
            pytest.fail(f"PostgreSQL required but unreachable: {exc!r}")
        pytest.skip(f"PostgreSQL not reachable: {type(exc).__name__}")
    yield database
    await database.drop_schema()
    await database.dispose()


@pytest.fixture
def repo(db):
    from src.database.repository import AuditRepository

    return AuditRepository(db)
