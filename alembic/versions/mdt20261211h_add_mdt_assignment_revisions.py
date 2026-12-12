"""add immutable encrypted MDT assignment revisions

Revision ID: mdt20261211h
Revises: mdt20261211g
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211h"
down_revision = "mdt20261211g"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_result_assignment_revisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("result_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("ranges_encrypted", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_mdt_result_assignment_revision_positive"),
        sa.ForeignKeyConstraint(["result_id"], ["mdt_transcription_results.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("result_id", "revision", name="uq_mdt_result_assignment_revision"),
    )
    op.create_index(
        "ix_mdt_result_assignment_latest", "mdt_result_assignment_revisions", ["result_id", "revision"],
    )


def downgrade() -> None:
    op.drop_index("ix_mdt_result_assignment_latest", table_name="mdt_result_assignment_revisions")
    op.drop_table("mdt_result_assignment_revisions")
