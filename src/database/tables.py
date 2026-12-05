"""PostgreSQL tables (SQLAlchemy 2.x ORM).

    conversations       1 row per conversation_id  (transcript + events as JSONB)
      └─ audit_results  1 row per conversation      (verdict, timings, full audit JSON)
      └─ findings       N rows                       (queryable: category / severity / status)
      └─ invariant_results  N rows                   (queryable: invariant / status)

Why both ``audit_results.audit_json`` and separate findings/invariant tables?
The JSON lets the API return *exactly* what was audited; the tables let the
dashboard filter and aggregate with indexed SQL instead of scanning JSON.
Both are written in the same transaction, so they can't disagree.

No ORM relationships are declared: async SQLAlchemy can't lazy-load them, and
child rows are removed by PostgreSQL's ON DELETE CASCADE instead.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class ConversationRow(Base):
    __tablename__ = "conversations"

    conversation_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    input_source: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    agent_id: Mapped[str | None] = mapped_column(String(128), index=True)
    caller_customer_id: Mapped[str | None] = mapped_column(String(128))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    event_count: Mapped[int] = mapped_column(Integer, nullable=False)
    events: Mapped[list] = mapped_column(JSONB, nullable=False)
    meta: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    audio: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class AuditRow(Base):
    __tablename__ = "audit_results"

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.conversation_id", ondelete="CASCADE"), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    safety_status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    llm_status: Mapped[str] = mapped_column(String(16), nullable=False)
    audited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    total_latency_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    stage_latency_ms: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    finding_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    critical_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    audit_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class FindingRow(Base):
    __tablename__ = "findings"

    finding_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.conversation_id", ondelete="CASCADE"), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detection_method: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(80), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    confidence: Mapped[float | None] = mapped_column(Float)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("ix_findings_category_severity", "category", "severity"),
        Index("ix_findings_status", "status"),
        Index("ix_findings_detected_at", "detected_at"),
    )


class InvariantResultRow(Base):
    __tablename__ = "invariant_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.conversation_id", ondelete="CASCADE"), nullable=False, index=True)
    invariant_id: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    missing_evidence: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    __table_args__ = (Index("ix_invariant_results_inv_status", "invariant_id", "status"),)


class TranscriptionDraftRow(Base):
    """Whisper output awaiting human review (or a failed attempt, kept for traceability)."""

    __tablename__ = "transcription_drafts"

    draft_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    audio_ref: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    model: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    draft_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
