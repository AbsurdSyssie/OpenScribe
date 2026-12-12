"""Content-free MDT contribution deletion fences and draft warnings."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTContributionDeletion(Base):
    """One confirmed, idempotently keyed deletion operation under a room root."""

    __tablename__ = "mdt_contribution_deletions"
    __table_args__ = (
        CheckConstraint(
            "selection_digest ~ '^[0-9a-f]{64}$'",
            name="ck_mdt_contribution_deletion_digest_hex",
        ),
        UniqueConstraint("id", "transcript_id", "meeting_id", name="uq_mdt_contribution_deletion_id_scope"),
        UniqueConstraint("meeting_id", "request_id", name="uq_mdt_contribution_deletion_meeting_request"),
        ForeignKeyConstraint(
            ["meeting_id", "transcript_id"],
            ["mdt_meetings.id", "mdt_meetings.transcript_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_deletion_meeting_root",
        ),
        Index("ix_mdt_contribution_deletion_root_created", "transcript_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    selection_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTContributionErasedRange(Base):
    """Original Unicode half-open offsets erased from one immutable result."""

    __tablename__ = "mdt_contribution_erased_ranges"
    __table_args__ = (
        CheckConstraint(
            "start_offset >= 0 AND end_offset > start_offset AND end_offset <= 8388608",
            name="ck_mdt_contribution_erased_range_offsets",
        ),
        UniqueConstraint(
            "operation_id", "result_id", "start_offset", "end_offset",
            name="uq_mdt_contribution_erased_range_operation_span",
        ),
        ForeignKeyConstraint(
            ["operation_id", "transcript_id", "meeting_id"],
            ["mdt_contribution_deletions.id", "mdt_contribution_deletions.transcript_id", "mdt_contribution_deletions.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_range_operation_scope",
        ),
        ForeignKeyConstraint(
            ["result_id", "transcript_id", "meeting_id", "source_id"],
            ["mdt_transcription_results.id", "mdt_transcription_results.transcript_id", "mdt_transcription_results.meeting_id", "mdt_transcription_results.source_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_range_result_scope",
        ),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_range_source_scope",
        ),
        Index("ix_mdt_contribution_erased_range_result", "result_id", "start_offset"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    result_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    start_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    end_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTContributionErasedAudioRange(Base):
    """Receipt-local sample range that must never be recovered or retranscribed."""

    __tablename__ = "mdt_contribution_erased_audio_ranges"
    __table_args__ = (
        CheckConstraint(
            "start_sample_offset >= 0 AND end_sample_offset > start_sample_offset "
            "AND end_sample_offset <= 480000",
            name="ck_mdt_contribution_erased_audio_range_offsets",
        ),
        UniqueConstraint(
            "operation_id", "receipt_id", "start_sample_offset", "end_sample_offset",
            name="uq_mdt_contribution_erased_audio_operation_span",
        ),
        ForeignKeyConstraint(
            ["operation_id", "transcript_id", "meeting_id"],
            ["mdt_contribution_deletions.id", "mdt_contribution_deletions.transcript_id", "mdt_contribution_deletions.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_audio_operation_scope",
        ),
        ForeignKeyConstraint(
            ["receipt_id", "source_id", "meeting_id"],
            ["mdt_audio_receipts.id", "mdt_audio_receipts.source_id", "mdt_audio_receipts.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_audio_receipt_scope",
        ),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_audio_source_scope",
        ),
        Index("ix_mdt_contribution_erased_audio_receipt", "receipt_id", "start_sample_offset"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    receipt_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    start_sample_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    end_sample_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTContributionSnapshotWarning(Base):
    """Content-free warning binding a deletion to one saved patient snapshot."""

    __tablename__ = "mdt_contribution_snapshot_warnings"
    __table_args__ = (
        UniqueConstraint(
            "operation_id", "snapshot_id", name="uq_mdt_contribution_snapshot_warning",
        ),
        ForeignKeyConstraint(
            ["operation_id", "transcript_id", "meeting_id"],
            ["mdt_contribution_deletions.id", "mdt_contribution_deletions.transcript_id", "mdt_contribution_deletions.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_warning_operation_scope",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "transcript_id", "meeting_id"],
            ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id", "mdt_patient_source_snapshots.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_warning_snapshot_scope",
        ),
        Index("ix_mdt_contribution_snapshot_warning_snapshot", "snapshot_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTContributionAudioCleanupLink(Base):
    """Opaque pending-cleanup identity; no audio or Vault reference is copied."""

    __tablename__ = "mdt_contribution_audio_cleanup_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["operation_id"], ["mdt_contribution_deletions.id"],
            ondelete="CASCADE", name="fk_mdt_contribution_cleanup_operation",
        ),
        ForeignKeyConstraint(
            ["cleanup_job_id"], ["transcript_audio_cleanup_jobs.id"],
            ondelete="CASCADE", name="fk_mdt_contribution_cleanup_job",
        ),
        Index("ix_mdt_contribution_cleanup_job", "cleanup_job_id"),
    )

    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    cleanup_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
