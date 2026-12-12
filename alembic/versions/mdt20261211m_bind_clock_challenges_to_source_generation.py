"""bind MDT clock challenges to source generations

Revision ID: mdt20261211m
Revises: mdt20261211l
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211m"
down_revision = "mdt20261211l"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mdt_capture_clock_anchors",
        sa.Column("source_generation_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_mdt_clock_anchor_source_epoch_generation_frame",
        "mdt_capture_clock_anchors",
        ["source_id", "capture_epoch", "source_generation_id", "frame"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_mdt_clock_anchor_source_epoch_generation_frame",
        table_name="mdt_capture_clock_anchors",
    )
    op.drop_column("mdt_capture_clock_anchors", "source_generation_id")
