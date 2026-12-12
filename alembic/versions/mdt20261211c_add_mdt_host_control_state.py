"""add MDT host control lease and capture lifecycle state

Revision ID: mdt20261211c
Revises: mdt20261211b
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211c"
down_revision = "mdt20261211b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_control_states",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capture_state", sa.String(length=16), server_default="idle", nullable=False),
        sa.Column("controller_epoch", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("capture_epoch", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("host_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("host_last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("host_disconnected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("capture_state IN ('idle', 'recording', 'paused', 'stopped')", name="ck_mdt_control_states_capture_state"),
        sa.CheckConstraint("controller_epoch >= 0", name="ck_mdt_control_states_controller_epoch"),
        sa.CheckConstraint("capture_epoch >= 0", name="ck_mdt_control_states_capture_epoch"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("meeting_id", name="uq_mdt_control_states_meeting"),
    )


def downgrade() -> None:
    op.drop_table("mdt_control_states")
