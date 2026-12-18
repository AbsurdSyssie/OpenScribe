"""Patient-scoped source snapshots for owner-only MDT drafts."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTPatientSourceSnapshot(Base):
    """Durable, content-free header for one saved patient input revision."""

    __tablename__ = "mdt_patient_source_snapshots"
    __table_args__ = (
        CheckConstraint("source_revision >= 0", name="ck_mdt_patient_source_snapshot_revision_nonnegative"),
        CheckConstraint("recording_coverage_version IS NULL OR recording_coverage_version = 1", name="ck_mdt_patient_snapshot_coverage_version"),
        CheckConstraint("attribution_style IS NULL OR attribution_style IN ('role', 'role_name')", name="ck_mdt_patient_snapshot_attribution_style"),
        CheckConstraint(
            "patient_source_change_revision IS NULL OR patient_source_change_revision >= 0",
            name="ck_mdt_patient_source_snapshot_change_revision_nonnegative",
        ),
        UniqueConstraint("id", "transcript_id", name="uq_mdt_patient_source_snapshot_id_root"),
        UniqueConstraint("id", "transcript_id", "meeting_id", name="uq_mdt_patient_source_snapshot_id_scope"),
        ForeignKeyConstraint(
            ["meeting_id", "transcript_id"], ["mdt_meetings.id", "mdt_meetings.transcript_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_meeting_root",
        ),
        ForeignKeyConstraint(
            ["patient_id", "meeting_id"], ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_patient_meeting",
        ),
        Index("ix_mdt_patient_source_snapshot_patient_created", "patient_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False,
    )
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    patient_source_change_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    patient_assignment_changed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    recording_coverage_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # NULL identifies a legacy snapshot that predates role attribution.
    attribution_style: Mapped[str | None] = mapped_column(String(12), nullable=True)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTPatientSnapshotSegment(Base):
    """Content-free range provenance; private text is stored in a child payload."""

    __tablename__ = "mdt_patient_snapshot_segments"
    __table_args__ = (
        CheckConstraint("segment_order >= 0 AND segment_order < 100000", name="ck_mdt_patient_snapshot_segment_order_bounded"),
        CheckConstraint("start_offset >= 0 AND end_offset > start_offset AND end_offset <= 8388608", name="ck_mdt_patient_snapshot_segment_offsets"),
        CheckConstraint("assignment_revision >= 0", name="ck_mdt_patient_snapshot_segment_assignment_revision"),
        UniqueConstraint("snapshot_id", "segment_order", name="uq_mdt_patient_snapshot_segment_order"),
        ForeignKeyConstraint(
            ["snapshot_id", "transcript_id", "meeting_id"],
            ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id", "mdt_patient_source_snapshots.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_segment_snapshot_scope",
        ),
        ForeignKeyConstraint(
            ["result_id", "transcript_id", "meeting_id", "source_id"],
            ["mdt_transcription_results.id", "mdt_transcription_results.transcript_id", "mdt_transcription_results.meeting_id", "mdt_transcription_results.source_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_segment_result_scope",
        ),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_segment_source_scope",
        ),
        Index("ix_mdt_patient_snapshot_segment_result", "result_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    result_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    segment_order: Mapped[int] = mapped_column(Integer, nullable=False)
    start_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    end_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    assignment_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attribution_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    source_segment_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTPatientSnapshotPayload(Base):
    """Separately deletable owner-encrypted text for one provenance segment."""

    __tablename__ = "mdt_patient_snapshot_payloads"

    segment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_patient_snapshot_segments.id", ondelete="CASCADE"), primary_key=True,
    )
    payload_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    # Role/name spans are encrypted and deleted with the same segment payload.
    attribution_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
