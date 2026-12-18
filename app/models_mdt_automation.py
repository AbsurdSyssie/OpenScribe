"""Durable, content-free automation intent for MDT patient drafts."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTGenerationIntent(Base):
    __tablename__ = "mdt_generation_intents"
    __table_args__ = (
        CheckConstraint("switch_revision > 0", name="ck_mdt_generation_intent_switch_revision"),
        CheckConstraint("state IN ('pending', 'waiting', 'held', 'claimed', 'completed', 'cancelled')", name="ck_mdt_generation_intent_state"),
        UniqueConstraint("meeting_id", "patient_id", "switch_revision", name="uq_mdt_generation_intent_switch"),
        ForeignKeyConstraint(["patient_id", "meeting_id"], ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"], ondelete="CASCADE", name="fk_mdt_generation_intent_patient_meeting"),
        Index("ix_mdt_generation_intent_due", "state", "due_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    switch_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    capture_interval_order: Mapped[int] = mapped_column(BigInteger, nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    reason: Mapped[str | None] = mapped_column(String(48), nullable=True)
    draft_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("generated_documents.id", ondelete="SET NULL"), nullable=True)
    blocked_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_ingestion_jobs.id", ondelete="SET NULL"), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
