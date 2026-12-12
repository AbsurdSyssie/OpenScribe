"""Content-free, short-lived MDT source clock handshake metadata."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class MDTClockChallenge(Base):
    """One source/epoch-bound, single-use server-clock challenge."""

    __tablename__ = "mdt_capture_clock_anchors"
    __table_args__ = (
        CheckConstraint("capture_epoch >= 1", name="ck_mdt_clock_anchor_epoch_positive"),
        CheckConstraint(
            "frame IS NULL OR (frame >= 0 AND frame <= 9007199254740991)",
            name="ck_mdt_clock_anchor_frame_range",
        ),
        CheckConstraint(
            "(acknowledged_at IS NULL AND frame IS NULL) OR "
            "(acknowledged_at IS NOT NULL AND frame IS NOT NULL)",
            name="ck_mdt_clock_anchor_ack_frame_pair",
        ),
        CheckConstraint(
            "acknowledged_at IS NULL OR acknowledged_at >= issued_at",
            name="ck_mdt_clock_anchor_ack_after_issue",
        ),
        ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_clock_anchor_source_meeting",
        ),
        UniqueConstraint(
            "source_id", "capture_epoch", "frame",
            name="uq_mdt_clock_anchor_source_epoch_frame",
        ),
        Index("ix_mdt_clock_anchor_source_epoch_issued", "source_id", "capture_epoch", "issued_at"),
        Index(
            "ix_mdt_clock_anchor_source_epoch_generation_frame",
            "source_id", "capture_epoch", "source_generation_id", "frame",
        ),
    )

    challenge_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    capture_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # NULL is retained for pre-generation rows and internal legacy callers.
    source_generation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    frame: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
