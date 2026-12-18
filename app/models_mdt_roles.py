"""Team-level role choices and encrypted, meeting-local snapshots."""
from uuid import UUID, uuid4

from sqlalchemy import Boolean, ForeignKey, ForeignKeyConstraint, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class MDTTeamRoles(Base):
    __tablename__ = "mdt_team_roles"
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    labels: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(default=1)


class MDTMeetingRole(Base):
    __tablename__ = "mdt_meeting_roles"
    __table_args__ = (UniqueConstraint("id", "meeting_id", name="uq_mdt_role_room"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    meeting_id: Mapped[UUID] = mapped_column(ForeignKey("mdt_meetings.id", ondelete="CASCADE"), index=True)
    label_encrypted: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class MDTLocalAttendee(Base):
    __tablename__ = "mdt_local_attendees"
    __table_args__ = (
        UniqueConstraint("id", "meeting_id", name="uq_mdt_local_room"),
        ForeignKeyConstraint(["role_id", "meeting_id"], ["mdt_meeting_roles.id", "mdt_meeting_roles.meeting_id"],
                             ondelete="CASCADE", name="fk_mdt_local_role"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    meeting_id: Mapped[UUID] = mapped_column(index=True)
    role_id: Mapped[UUID]
    name_encrypted: Mapped[str] = mapped_column(Text)
