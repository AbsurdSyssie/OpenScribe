"""add bounded MDT capture clock anchors

Revision ID: mdt20261211j
Revises: mdt20261211i
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211j"
down_revision = "mdt20261211i"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_capture_clock_anchors",
        sa.Column("challenge_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capture_epoch", sa.BigInteger(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("frame", sa.BigInteger(), nullable=True),
        sa.CheckConstraint("capture_epoch >= 1", name="ck_mdt_clock_anchor_epoch_positive"),
        sa.CheckConstraint(
            "frame IS NULL OR (frame >= 0 AND frame <= 9007199254740991)",
            name="ck_mdt_clock_anchor_frame_range",
        ),
        sa.CheckConstraint(
            "(acknowledged_at IS NULL AND frame IS NULL) OR "
            "(acknowledged_at IS NOT NULL AND frame IS NOT NULL)",
            name="ck_mdt_clock_anchor_ack_frame_pair",
        ),
        sa.CheckConstraint(
            "acknowledged_at IS NULL OR acknowledged_at >= issued_at",
            name="ck_mdt_clock_anchor_ack_after_issue",
        ),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_clock_anchor_source_meeting",
        ),
        sa.PrimaryKeyConstraint("challenge_id"),
        sa.UniqueConstraint(
            "source_id", "capture_epoch", "frame",
            name="uq_mdt_clock_anchor_source_epoch_frame",
        ),
    )
    op.create_index(
        "ix_mdt_clock_anchor_source_epoch_issued", "mdt_capture_clock_anchors",
        ["source_id", "capture_epoch", "issued_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_mdt_clock_anchor_source_epoch_issued", table_name="mdt_capture_clock_anchors")
    op.drop_table("mdt_capture_clock_anchors")
