"""Immutable owner-encrypted transcription results for accepted MDT audio."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTTranscriptionResult(Base):
    """One immutable transcription publication for an accepted audio receipt."""

    __tablename__ = "mdt_transcription_results"
    __table_args__ = (
        CheckConstraint("capture_epoch >= 1", name="ck_mdt_transcription_results_epoch_positive"),
        CheckConstraint("sequence_no >= 0", name="ck_mdt_transcription_results_sequence_nonnegative"),
        UniqueConstraint("receipt_id", name="uq_mdt_transcription_results_receipt"),
        UniqueConstraint("ingestion_job_id", name="uq_mdt_transcription_results_job"),
        UniqueConstraint("id", "transcript_id", "meeting_id", "source_id", name="uq_mdt_transcription_results_scope_source"),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"],
            ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE",
            name="fk_mdt_transcription_results_source_meeting",
        ),
        Index("ix_mdt_transcription_results_meeting_sequence", "meeting_id", "created_at", "id"),
        Index("ix_mdt_transcription_results_source_epoch", "source_id", "capture_epoch", "sequence_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False,
    )
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    receipt_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_audio_receipts.id", ondelete="CASCADE"), nullable=False,
    )
    ingestion_job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcript_ingestion_jobs.id", ondelete="CASCADE"), nullable=False,
    )
    capture_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    transcript_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    turns_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    content_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
