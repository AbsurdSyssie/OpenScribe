"""add source-local transport generations

Revision ID: mdt20261211l
Revises: mdt20261211k
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211l"
down_revision = "mdt20261211k"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_source_connections",
        sa.Column("source_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("generation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capture_epoch", sa.BigInteger(), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_timeline_frame", sa.BigInteger(), nullable=False),
        sa.Column("next_sequence_no", sa.Integer(), nullable=False),
        sa.Column("next_sample_offset", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("capture_epoch >= 1", name="ck_mdt_source_connections_epoch_positive"),
        sa.CheckConstraint("first_timeline_frame >= 0", name="ck_mdt_source_connections_timeline_nonnegative"),
        sa.CheckConstraint("next_sequence_no >= 0", name="ck_mdt_source_connections_sequence_nonnegative"),
        sa.CheckConstraint("next_sample_offset >= 0", name="ck_mdt_source_connections_sample_nonnegative"),
        sa.CheckConstraint(
            "previous_activated_at IS NULL OR previous_activated_at <= activated_at",
            name="ck_mdt_source_connections_activation_monotonic",
        ),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_source_connections_source_meeting",
        ),
        sa.UniqueConstraint("generation_id", name="uq_mdt_source_connections_generation"),
    )


def downgrade() -> None:
    op.drop_table("mdt_source_connections")
