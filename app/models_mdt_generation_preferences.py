"""Content-free owner choices for MDT patient draft templates."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTMeetingTemplatePreference(Base):
    """The optional default prompt template for one MDT meeting."""

    __tablename__ = "mdt_meeting_template_preferences"

    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey(
            "mdt_meetings.id", ondelete="CASCADE",
            name="fk_mdt_meeting_template_preference_meeting",
        ), primary_key=True,
    )
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MDTPatientTemplatePreference(Base):
    """A selected template or an explicit inheritance choice for one patient."""

    __tablename__ = "mdt_patient_template_preferences"
    __table_args__ = (
        CheckConstraint(
            "selection_mode IN ('inherit', 'selected')",
            name="ck_mdt_patient_template_preference_mode",
        ),
        CheckConstraint(
            "(selection_mode = 'inherit' AND template_id IS NULL) OR "
            "(selection_mode = 'selected' AND template_id IS NOT NULL)",
            name="ck_mdt_patient_template_preference_template_shape",
        ),
        ForeignKeyConstraint(
            ["patient_id", "meeting_id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            ondelete="CASCADE",
            name="fk_mdt_patient_template_preference_patient_meeting",
        ),
    )

    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    selection_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="inherit", server_default="inherit")
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
