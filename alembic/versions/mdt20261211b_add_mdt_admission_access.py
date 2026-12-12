"""add MDT meeting admission access

Revision ID: mdt20261211b
Revises: mdt20261211a
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211b"
down_revision = "mdt20261211a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_invitations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id_at_issue", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selector", sa.String(length=64), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_mdt_invitations_status"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("selector", name="uq_mdt_invitations_selector"),
    )
    op.create_index("ix_mdt_invitations_meeting_status", "mdt_invitations", ["meeting_id", "status"])

    op.create_table(
        "mdt_waiting_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("display_name_encrypted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('waiting', 'approved', 'revoked', 'left')", name="ck_mdt_waiting_entries_status"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "meeting_id", name="uq_mdt_waiting_entries_id_meeting"),
    )
    op.create_index("ix_mdt_waiting_entries_meeting_status", "mdt_waiting_entries", ["meeting_id", "status"])

    op.create_table(
        "mdt_room_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id_at_issue", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("waiting_entry_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("selector", sa.String(length=64), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("browser_digest", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('waiting', 'guest')", name="ck_mdt_room_credentials_kind"),
        sa.ForeignKeyConstraint(
            ["waiting_entry_id", "meeting_id"],
            ["mdt_waiting_entries.id", "mdt_waiting_entries.meeting_id"],
            ondelete="CASCADE",
            name="fk_mdt_room_credentials_entry_meeting",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("selector", name="uq_mdt_room_credentials_selector"),
    )
    op.create_index("ix_mdt_room_credentials_meeting_kind", "mdt_room_credentials", ["meeting_id", "kind"])


def downgrade() -> None:
    op.drop_index("ix_mdt_room_credentials_meeting_kind", table_name="mdt_room_credentials")
    op.drop_table("mdt_room_credentials")
    op.drop_index("ix_mdt_waiting_entries_meeting_status", table_name="mdt_waiting_entries")
    op.drop_table("mdt_waiting_entries")
    op.drop_index("ix_mdt_invitations_meeting_status", table_name="mdt_invitations")
    op.drop_table("mdt_invitations")
