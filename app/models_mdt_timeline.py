"""Content-free MDT patient-selection timeline metadata."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTSelectionTimeline(Base):
    """Current known selection and monotonic switch cursor for one meeting."""

    __tablename__ = "mdt_selection_timelines"
    __table_args__ = (
        CheckConstraint("last_event_order > 0", name="ck_mdt_selection_timeline_order_positive"),
        CheckConstraint("revision > 0", name="ck_mdt_selection_timeline_revision_positive"),
        ForeignKeyConstraint(
            ["selected_patient_id", "meeting_id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            name="fk_mdt_selection_timelines_patient_meeting",
        ),
    )

    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), primary_key=True,
    )
    selected_patient_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    last_event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_event_order: Mapped[int] = mapped_column(BigInteger, nullable=False)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTPatientSwitchEvent(Base):
    """One append-only explicit host patient selection state change."""

    __tablename__ = "mdt_patient_switch_events"
    __table_args__ = (
        CheckConstraint("event_order > 0", name="ck_mdt_patient_switch_event_order_positive"),
        UniqueConstraint("meeting_id", "event_order", name="uq_mdt_patient_switch_event_order"),
        Index("ix_mdt_patient_switch_event_timeline", "meeting_id", "selected_at", "event_order"),
        ForeignKeyConstraint(
            ["selected_patient_id", "meeting_id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            name="fk_mdt_patient_switch_events_patient_meeting",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False,
    )
    selected_patient_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    selected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    event_order: Mapped[int] = mapped_column(BigInteger, nullable=False)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    undo_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
