"""Meeting-scoped admission metadata; secrets are stored only as owner-keyed digests."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MDTInvitation(Base):
    __tablename__ = "mdt_invitations"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'revoked')", name="ck_mdt_invitations_status"),
        CheckConstraint(
            "(require_pin = false AND pin_digest IS NULL AND pin_encrypted IS NULL) "
            "OR (require_pin = true AND pin_digest IS NOT NULL AND pin_encrypted IS NOT NULL)",
            name="ck_mdt_invitation_pin_fields",
        ),
        Index("ix_mdt_invitations_meeting_status", "meeting_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False)
    # A stale-grant fence only; current authority always comes from the root.
    team_id_at_issue: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    selector: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    # Reusable links are owner-encrypted for explicit host redisplay. The
    # keyed digest remains the value used for guest verification.
    token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    require_pin: Mapped[bool] = mapped_column(default=False, server_default="false", nullable=False)
    pin_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pin_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MDTWaitingEntry(Base):
    __tablename__ = "mdt_waiting_entries"
    __table_args__ = (
        CheckConstraint("status IN ('waiting', 'approved', 'revoked', 'left')", name="ck_mdt_waiting_entries_status"),
        UniqueConstraint("id", "meeting_id", name="uq_mdt_waiting_entries_id_meeting"),
        ForeignKeyConstraint(
            ["role_id", "meeting_id"], ["mdt_meeting_roles.id", "mdt_meeting_roles.meeting_id"],
            ondelete="RESTRICT", name="fk_mdt_waiting_role_meeting",
        ),
        Index("ix_mdt_waiting_entries_meeting_status", "meeting_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False)
    display_name_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    role_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="waiting", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class MDTRoomCredential(Base):
    """Rotating browser-bound grant. Waiting and admitted grants are distinct rows."""
    __tablename__ = "mdt_room_credentials"
    __table_args__ = (
        CheckConstraint("kind IN ('waiting', 'guest')", name="ck_mdt_room_credentials_kind"),
        ForeignKeyConstraint(
            ["waiting_entry_id", "meeting_id"],
            ["mdt_waiting_entries.id", "mdt_waiting_entries.meeting_id"],
            ondelete="CASCADE",
            name="fk_mdt_room_credentials_entry_meeting",
        ),
        Index("ix_mdt_room_credentials_meeting_kind", "meeting_id", "kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Compared with the current root team to revoke pre-transfer grants.
    team_id_at_issue: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    waiting_entry_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    selector: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    browser_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
