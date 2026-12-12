"""Immutable encrypted revision history for MDT source text assignments."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTResultAssignmentRevision(Base):
    """One complete, encrypted range partition for an immutable source result."""

    __tablename__ = "mdt_result_assignment_revisions"
    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_mdt_result_assignment_revision_positive"),
        UniqueConstraint("result_id", "revision", name="uq_mdt_result_assignment_revision"),
        Index("ix_mdt_result_assignment_latest", "result_id", "revision"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mdt_transcription_results.id", ondelete="CASCADE"), nullable=False,
    )
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ranges_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
