"""MDT capture source metadata. Audio and transcript content live elsewhere."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, BigInteger, CheckConstraint, DateTime, Float, ForeignKey, ForeignKeyConstraint, Index, Integer, JSON, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTSource(Base):
    """One host- or participant-controlled microphone source in a meeting."""

    __tablename__ = "mdt_sources"
    __table_args__ = (
        CheckConstraint("source_kind IN ('host', 'participant')", name="ck_mdt_sources_kind"),
        CheckConstraint("source_kind = 'host' OR owner_waiting_entry_id IS NOT NULL", name="ck_mdt_sources_participant_owner"),
        CheckConstraint("source_kind = 'participant' OR owner_waiting_entry_id IS NULL", name="ck_mdt_sources_host_owner"),
        CheckConstraint("host_muted IN (true, false) AND participant_muted IN (true, false)", name="ck_mdt_sources_mute_flags"),
        UniqueConstraint("id", "meeting_id", name="uq_mdt_sources_id_meeting"),
        ForeignKeyConstraint(
            ["owner_waiting_entry_id", "meeting_id"],
            ["mdt_waiting_entries.id", "mdt_waiting_entries.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_sources_owner_entry_meeting",
        ),
        Index("ix_mdt_sources_meeting_created", "meeting_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Participant identity is an opaque admitted-entry ID; its display name remains encrypted.
    owner_waiting_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    label_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    host_muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    participant_muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # Source-level request, frozen into each capture epoch's first STT snapshot.
    diarization_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class MDTSourceRosterEntry(Base):
    """Encrypted source-local names; a shared mic can list several attendees."""

    __tablename__ = "mdt_source_roster_entries"
    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_mdt_source_roster_position"),
        UniqueConstraint("source_id", "position", name="uq_mdt_source_roster_position"),
        UniqueConstraint("id", "meeting_id", name="uq_mdt_source_roster_id_meeting"),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_source_roster_source_meeting",
        ),
        ForeignKeyConstraint(
            ["waiting_entry_id", "meeting_id"], ["mdt_waiting_entries.id", "mdt_waiting_entries.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_source_roster_waiting_meeting",
        ),
        ForeignKeyConstraint(["local_attendee_id", "meeting_id"], ["mdt_local_attendees.id", "mdt_local_attendees.meeting_id"],
                             ondelete="CASCADE", name="fk_mdt_roster_local"),
        Index("ix_mdt_source_roster_source", "source_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    waiting_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    local_attendee_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    display_name_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTAudioReceipt(Base):
    """Content-free receipt metadata for one accepted source range.

    Audio bytes stay in Vault and transfer to the linked ingestion job in the
    same transaction. The receipt keeps only a keyed request fingerprint and
    timing/provenance metadata for idempotency and the later MDT result worker.
    """

    __tablename__ = "mdt_audio_receipts"
    __table_args__ = (
        CheckConstraint("capture_epoch >= 1", name="ck_mdt_audio_receipts_epoch_positive"),
        CheckConstraint("sequence_no >= 0", name="ck_mdt_audio_receipts_sequence_nonnegative"),
        CheckConstraint("first_sample_offset >= 0", name="ck_mdt_audio_receipts_sample_offset_nonnegative"),
        CheckConstraint("sample_count > 0", name="ck_mdt_audio_receipts_sample_count_positive"),
        CheckConstraint("timeline_sample_rate = 16000", name="ck_mdt_audio_receipts_timeline_rate"),
        CheckConstraint("source_audio_size_bytes > 0", name="ck_mdt_audio_receipts_audio_size_positive"),
        CheckConstraint("source_audio_duration_seconds > 0", name="ck_mdt_audio_receipts_duration_positive"),
        CheckConstraint("json_typeof(timing_evidence_json) = 'object'", name="ck_mdt_audio_receipts_timing_evidence_object"),
        CheckConstraint(
            "timing_evidence_fingerprint IS NULL OR length(timing_evidence_fingerprint) = 64",
            name="ck_mdt_audio_receipts_timing_fingerprint_length",
        ),
        UniqueConstraint("source_id", "capture_epoch", "sequence_no", name="uq_mdt_audio_receipts_source_epoch_sequence"),
        UniqueConstraint("id", "source_id", "meeting_id", name="uq_mdt_audio_receipts_id_source_meeting"),
        ForeignKeyConstraint(
            ["capture_window_id", "source_id", "meeting_id", "capture_epoch"],
            ["mdt_capture_windows.id", "mdt_capture_windows.source_id", "mdt_capture_windows.meeting_id", "mdt_capture_windows.capture_epoch"],
            ondelete="CASCADE",
            name="fk_mdt_audio_receipts_window_scope",
        ),
        UniqueConstraint("ingestion_job_id", name="uq_mdt_audio_receipts_ingestion_job"),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_audio_receipts_source_meeting",
        ),
        Index("ix_mdt_audio_receipts_meeting_created", "meeting_id", "created_at"),
        Index("ix_mdt_audio_receipts_source_epoch", "source_id", "capture_epoch", "sequence_no"),
        Index("ix_mdt_audio_receipts_window_scope", "capture_window_id", "source_id", "capture_epoch", "sequence_no"),
        Index("ix_mdt_audio_receipts_window_first_utc", "capture_window_id", "coverage_first_earliest_at", "sequence_no", postgresql_where=text("json_array_length(timing_spans_json) > 1")),
        Index("ix_mdt_audio_receipts_window_gap_predecessor_utc", "capture_window_id", "coverage_predecessor_latest_at", "sequence_no", postgresql_where=text("json_typeof(gap_json) = 'object'")),
        Index("ix_mdt_audio_receipts_source_first_utc", "source_id", "capture_epoch", "coverage_first_earliest_at", "sequence_no"),
        Index("ix_mdt_audio_receipts_meeting_untracked_coverage", "meeting_id", "created_at", postgresql_where=text("capture_window_id IS NULL OR coverage_first_earliest_at IS NULL OR coverage_last_latest_at IS NULL OR (json_typeof(gap_json) = 'object' AND coverage_predecessor_latest_at IS NULL)")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    capture_window_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    capture_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    first_sample_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False)
    timeline_sample_rate: Mapped[int] = mapped_column(Integer, nullable=False)
    timing_spans_json: Mapped[list[dict[str, int]]] = mapped_column(JSON, nullable=False)
    timing_evidence_json: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    timing_evidence_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    coverage_first_earliest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    coverage_last_latest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    coverage_predecessor_latest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    gap_json: Mapped[dict[str, int | None] | None] = mapped_column(JSON, nullable=True)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_audio_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    source_audio_duration_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    ingestion_job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcript_ingestion_jobs.id", ondelete="SET NULL"), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
