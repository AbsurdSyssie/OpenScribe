"""add MDT capture source and source-local roster metadata

Revision ID: mdt20261211d
Revises: mdt20261211c
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211d"
down_revision = "mdt20261211c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_kind", sa.String(length=16), nullable=False),
        sa.Column("owner_waiting_entry_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("label_encrypted", sa.Text(), nullable=False),
        sa.Column("host_muted", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("participant_muted", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("source_kind IN ('host', 'participant')", name="ck_mdt_sources_kind"),
        sa.CheckConstraint("source_kind = 'host' OR owner_waiting_entry_id IS NOT NULL", name="ck_mdt_sources_participant_owner"),
        sa.CheckConstraint("source_kind = 'participant' OR owner_waiting_entry_id IS NULL", name="ck_mdt_sources_host_owner"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["owner_waiting_entry_id", "meeting_id"],
            ["mdt_waiting_entries.id", "mdt_waiting_entries.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_sources_owner_entry_meeting",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "meeting_id", name="uq_mdt_sources_id_meeting"),
    )
    op.create_index("ix_mdt_sources_meeting_created", "mdt_sources", ["meeting_id", "created_at"])

    op.create_table(
        "mdt_source_roster_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("waiting_entry_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("display_name_encrypted", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("position >= 0", name="ck_mdt_source_roster_position"),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_source_roster_source_meeting",
        ),
        sa.ForeignKeyConstraint(
            ["waiting_entry_id", "meeting_id"], ["mdt_waiting_entries.id", "mdt_waiting_entries.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_source_roster_waiting_meeting",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "meeting_id", name="uq_mdt_source_roster_id_meeting"),
        sa.UniqueConstraint("source_id", "position", name="uq_mdt_source_roster_position"),
    )
    op.create_index("ix_mdt_source_roster_source", "mdt_source_roster_entries", ["source_id"])


def downgrade() -> None:
    op.drop_index("ix_mdt_source_roster_source", table_name="mdt_source_roster_entries")
    op.drop_table("mdt_source_roster_entries")
    op.drop_index("ix_mdt_sources_meeting_created", table_name="mdt_sources")
    op.drop_table("mdt_sources")
