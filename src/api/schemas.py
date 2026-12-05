"""Request / response bodies for the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.database.repository import StorageStatus
from src.models import AuditResult, Conversation, SafetyStatus


class ManualAuditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, description="Transcript, one 'Speaker: text' turn per line")
    conversation_id: str | None = None
    agent_id: str | None = None
    caller_customer_id: str | None = None


class AuditResponse(BaseModel):
    """A single audited conversation, including the normalised transcript."""

    conversation: Conversation
    warnings: list[str] = []
    storage: StorageStatus
    audit: AuditResult


class BatchItem(BaseModel):
    index: int
    label: str
    ok: bool
    conversation_id: str | None = None
    safety_status: SafetyStatus | None = None
    storage: StorageStatus | None = None
    errors: list[str] = []
    warnings: list[str] = []
    audit: AuditResult | None = None


class BatchResponse(BaseModel):
    total: int
    succeeded: int
    failed: int
    summary: dict[str, int]
    items: list[BatchItem]

