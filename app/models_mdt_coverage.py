"""Content-free, immutable MDT capture generation windows."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class MDTCaptureWindow(Base):
    __tablename__ = "mdt_capture_windows"
    __table_args__ = (
        CheckConstraint("capture_epoch >= 1", name="ck_mdt_capture_windows_epoch"),
        CheckConstraint("authorized_at <= ended_at OR ended_at IS NULL OR clock_regressed", name="ck_mdt_capture_windows_end_order"),
        CheckConstraint("terminal_reason IS NULL OR terminal_reason IN ('reconnected','paused','stopped','completed','closed','host_disconnected','muted','revoked','lease_expired','source_removed')", name="ck_mdt_capture_windows_reason"),
        CheckConstraint("finalization_outcome IS NULL OR finalization_outcome IN ('confirmed','incomplete')", name="ck_mdt_capture_windows_finalization"),
        CheckConstraint("(ended_at IS NULL AND end_observed_at IS NULL AND terminal_reason IS NULL AND clock_regressed = false) OR (ended_at IS NOT NULL AND end_observed_at IS NOT NULL AND terminal_reason IS NOT NULL)", name="ck_mdt_capture_windows_terminal_fields"),
        CheckConstraint("NOT clock_regressed OR ended_at IS NOT NULL", name="ck_mdt_capture_windows_clock_regression_boundary"),
        CheckConstraint("NOT clock_regressed OR finalization_outcome IS DISTINCT FROM 'confirmed'", name="ck_mdt_capture_windows_regressed_unconfirmed"),
        CheckConstraint("finalization_outcome <> 'confirmed' OR (finalized_at IS NOT NULL AND last_receipt_id IS NOT NULL AND last_sequence_no IS NOT NULL AND last_sample_end IS NOT NULL AND last_frame IS NOT NULL)", name="ck_mdt_capture_windows_confirmed_tail"),
        CheckConstraint("(first_receipt_id IS NULL AND first_sequence_no IS NULL AND first_sample_offset IS NULL AND first_frame IS NULL) OR (first_receipt_id IS NOT NULL AND first_sequence_no IS NOT NULL AND first_sample_offset IS NOT NULL AND first_frame IS NOT NULL)", name="ck_mdt_capture_windows_first_receipt_position"),
        CheckConstraint("(last_receipt_id IS NULL AND last_sequence_no IS NULL AND last_sample_end IS NULL AND last_frame IS NULL) OR (last_receipt_id IS NOT NULL AND last_sequence_no IS NOT NULL AND last_sample_end IS NOT NULL AND last_frame IS NOT NULL)", name="ck_mdt_capture_windows_last_receipt_position"),
        CheckConstraint("first_sequence_no IS NULL OR first_sequence_no >= 0", name="ck_mdt_capture_windows_first_sequence"),
        CheckConstraint("last_sequence_no IS NULL OR last_sequence_no >= 0", name="ck_mdt_capture_windows_last_sequence"),
        CheckConstraint("first_sample_offset IS NULL OR first_sample_offset >= 0", name="ck_mdt_capture_windows_first_sample"),
        CheckConstraint("last_sample_end IS NULL OR last_sample_end >= 0", name="ck_mdt_capture_windows_last_sample"),
        CheckConstraint("first_frame IS NULL OR first_frame >= 0", name="ck_mdt_capture_windows_first_frame"),
        CheckConstraint("last_frame IS NULL OR last_frame >= 0", name="ck_mdt_capture_windows_last_frame"),
        ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE", name="fk_mdt_capture_windows_transcript"),
        ForeignKeyConstraint(["meeting_id", "transcript_id"], ["mdt_meetings.id", "mdt_meetings.transcript_id"], ondelete="CASCADE", name="fk_mdt_capture_windows_meeting_root"),
        ForeignKeyConstraint(["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"], ondelete="CASCADE", name="fk_mdt_capture_windows_source_room"),
        UniqueConstraint("id", "source_id", "meeting_id", "capture_epoch", name="uq_mdt_capture_windows_id_scope"),
        Index("ix_mdt_capture_windows_source_open", "source_id", "ended_at"),
        Index("ix_mdt_capture_windows_meeting", "meeting_id", "authorized_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    capture_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    authorized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    first_receipt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    last_receipt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    first_sequence_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_sequence_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_sample_offset: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_sample_end: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_frame: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_frame: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    clock_regressed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    terminal_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    finalization_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
