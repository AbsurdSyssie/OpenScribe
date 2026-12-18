"""Owner-only MDT meeting and agenda metadata.

Clinical identifiers and meeting labels are encrypted under the host owner's
DEK. These rows cascade from the transcript retention root.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTMeeting(Base):
    __tablename__ = "mdt_meetings"
    __table_args__ = (
        UniqueConstraint("transcript_id", name="uq_mdt_meetings_transcript"),
        UniqueConstraint("id", "transcript_id", name="uq_mdt_meetings_id_transcript"),
        ForeignKeyConstraint(
            ["review_focus_patient_id", "id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            name="fk_mdt_meetings_review_focus_patient",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        CheckConstraint("status IN ('open', 'closed')", name="ck_mdt_meetings_status"),
        CheckConstraint("(status = 'open' AND closed_at IS NULL) OR (status = 'closed' AND closed_at IS NOT NULL)", name="ck_mdt_meetings_closed_at"),
        CheckConstraint("capture_coverage_version IS NULL OR capture_coverage_version = 1", name="ck_mdt_meetings_capture_coverage_version"),
        CheckConstraint("review_focus_revision >= 0", name="ck_mdt_meetings_review_focus_revision"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False,
    )
    attribution_style: Mapped[str] = mapped_column(String(12), default="role", server_default="role")
    next_patient_number: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    agenda_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    name_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    date_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open", nullable=False)
    capture_coverage_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # New rooms remain in preparation until the owner explicitly opens them.
    # Legacy rooms are migrated with is_new_room=False and opened_at set.
    is_new_room: Mapped[bool] = mapped_column(default=False, server_default="false", nullable=False)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_focus_patient_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    review_focus_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    patients: Mapped[list["MDTPatientAgendaEntry"]] = relationship(
        back_populates="meeting", cascade="all, delete-orphan", order_by="MDTPatientAgendaEntry.position",
        foreign_keys="MDTPatientAgendaEntry.meeting_id",
    )


class MDTPatientAgendaEntry(Base):
    __tablename__ = "mdt_patient_agenda_entries"
    __table_args__ = (
        UniqueConstraint("meeting_id", "patient_number", name="uq_mdt_agenda_number"),
        UniqueConstraint("meeting_id", "position", name="uq_mdt_patient_agenda_position"),
        UniqueConstraint("id", "meeting_id", name="uq_mdt_patient_agenda_id_meeting"),
        CheckConstraint("source_change_revision >= 0", name="ck_mdt_patient_agenda_source_change_revision_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False,
    )
    patient_number: Mapped[int | None] = mapped_column(Integer)
    deferred: Mapped[bool] = mapped_column(default=False, server_default="false")
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    source_change_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    patient_name_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hospital_id_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    nhs_number_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    date_of_birth_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    meeting: Mapped[MDTMeeting] = relationship(
        back_populates="patients", foreign_keys=[meeting_id],
    )
