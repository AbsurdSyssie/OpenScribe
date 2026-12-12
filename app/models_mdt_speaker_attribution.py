"""Current owner-encrypted speaker attribution state for one MDT result."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTResultSpeakerAttribution(Base):
    """One current state row; attribution history is intentionally not retained."""

    __tablename__ = "mdt_result_speaker_attributions"
    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_mdt_result_speaker_attribution_revision_positive"),
    )

    result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_transcription_results.id", ondelete="CASCADE"),
        primary_key=True, nullable=False,
    )
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
