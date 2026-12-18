"""Content-free host control state for an MDT room."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, BigInteger, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTControlState(Base):
    __tablename__ = "mdt_control_states"
    __table_args__ = (
        UniqueConstraint("meeting_id", name="uq_mdt_control_states_meeting"),
        CheckConstraint("capture_state IN ('idle', 'recording', 'paused', 'stopped')", name="ck_mdt_control_states_capture_state"),
        CheckConstraint("controller_epoch >= 0", name="ck_mdt_control_states_controller_epoch"),
        CheckConstraint("capture_epoch >= 0", name="ck_mdt_control_states_capture_epoch"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False,
    )
    capture_state: Mapped[str] = mapped_column(String(16), default="idle", server_default="idle", nullable=False)
    controller_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    capture_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    guests_suspended: Mapped[bool] = mapped_column(default=False, server_default="false", nullable=False)
    revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    host_lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recording_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    host_last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    host_disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
