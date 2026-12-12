"""Content-free active generation for one MDT capture source."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class MDTSourceConnection(Base):
    """Current source-local transport generation; it is not a bearer secret."""

    __tablename__ = "mdt_source_connections"
    __table_args__ = (
        CheckConstraint("capture_epoch >= 1", name="ck_mdt_source_connections_epoch_positive"),
        CheckConstraint("first_timeline_frame >= 0", name="ck_mdt_source_connections_timeline_nonnegative"),
        CheckConstraint("next_sequence_no >= 0", name="ck_mdt_source_connections_sequence_nonnegative"),
        CheckConstraint("next_sample_offset >= 0", name="ck_mdt_source_connections_sample_nonnegative"),
        CheckConstraint(
            "previous_activated_at IS NULL OR previous_activated_at <= activated_at",
            name="ck_mdt_source_connections_activation_monotonic",
        ),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_source_connections_source_meeting",
        ),
        UniqueConstraint("generation_id", name="uq_mdt_source_connections_generation"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    generation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, default=uuid.uuid4)
    capture_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    previous_activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_timeline_frame: Mapped[int] = mapped_column(BigInteger, nullable=False)
    next_sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    next_sample_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
