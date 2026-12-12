"""Content-free recording coverage warnings attached to immutable snapshots."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTPatientCoverageWarning(Base):
    __tablename__ = "mdt_patient_coverage_warnings"
    __table_args__ = (
        CheckConstraint("kind IN ('recording_gap', 'source_unavailable', 'capture_unconfirmed', 'unconfirmed_tail', 'coverage_unknown')", name="ck_mdt_patient_coverage_warning_kind"),
        CheckConstraint("confidence IN ('certain', 'unknown')", name="ck_mdt_patient_coverage_warning_confidence"),
        CheckConstraint("interval_start IS NULL OR interval_end IS NULL OR interval_end >= interval_start", name="ck_mdt_patient_coverage_warning_interval"),
        UniqueConstraint("snapshot_id", "evidence_id", name="uq_mdt_patient_coverage_warning_evidence"),
        ForeignKeyConstraint(["snapshot_id", "transcript_id", "meeting_id"], ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id", "mdt_patient_source_snapshots.meeting_id"], ondelete="CASCADE", name="fk_mdt_patient_coverage_warning_snapshot"),
        ForeignKeyConstraint(["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"], ondelete="CASCADE", name="fk_mdt_patient_coverage_warning_source"),
        Index("ix_mdt_patient_coverage_warning_snapshot", "snapshot_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    interval_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    interval_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
