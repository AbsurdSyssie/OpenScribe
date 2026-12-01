"""Durable metadata for clinician account transfers and capture leases."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TeamTransferRequest(Base):
    __tablename__ = "team_transfer_requests"
    __table_args__ = (
        CheckConstraint("status IN ('waiting', 'completed', 'cancelled', 'failed')", name="ck_team_transfer_requests_status"),
        CheckConstraint("destination_role IN ('user', 'leader')", name="ck_team_transfer_requests_destination_role"),
        CheckConstraint("blocker_code IS NULL OR blocker_code IN ('active_capture', 'provider_work', 'source_writes', 'open_split_review', 'split_intent_pending')", name="ck_team_transfer_requests_blocker"),
        Index(
            "uq_team_transfer_requests_owner_waiting",
            "owner_user_id",
            unique=True,
            postgresql_where=text("status = 'waiting'"),
        ),
        Index("ix_team_transfer_requests_work", "status", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    source_team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    destination_team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    destination_role: Mapped[str] = mapped_column(String(16), nullable=False)
    force: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_description_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="waiting")
    blocker_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    old_team_name: Mapped[str] = mapped_column(String(255), nullable=False)
    new_team_name: Mapped[str] = mapped_column(String(255), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notice_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class ConsultationFormerTeam(Base):
    __tablename__ = "consultation_former_teams"
    __table_args__ = (Index("ix_consultation_former_teams_team", "team_id"),)

    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), primary_key=True)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="RESTRICT"), primary_key=True)


class CaptureActivityLease(Base):
    __tablename__ = "capture_activity_leases"
    __table_args__ = (
        Index("ix_capture_activity_leases_owner_expiry", "owner_user_id", "lease_expires_at"),
        Index("ix_capture_activity_leases_transcript", "transcript_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
