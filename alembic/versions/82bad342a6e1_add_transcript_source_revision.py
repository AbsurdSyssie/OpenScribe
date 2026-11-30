"""Add transcript source revision and draft operation state."""

import sqlalchemy as sa
from alembic import op


revision = "82bad342a6e1"
down_revision = "7ca9e231d4b0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("source_revision", sa.BigInteger(), server_default=sa.text("0"), nullable=False))
    op.add_column("transcripts", sa.Column("draft_start_operation_id", sa.Uuid(), nullable=True))
    op.add_column("transcripts", sa.Column("draft_last_operation_id", sa.Uuid(), nullable=True))
    op.add_column("transcripts", sa.Column("draft_last_ack_encrypted", sa.Text(), nullable=True))
    op.create_unique_constraint("uq_transcripts_owner_draft_start", "transcripts", ["owner_user_id", "draft_start_operation_id"])


def downgrade() -> None:
    op.drop_constraint("uq_transcripts_owner_draft_start", "transcripts", type_="unique")
    op.drop_column("transcripts", "draft_last_ack_encrypted")
    op.drop_column("transcripts", "draft_last_operation_id")
    op.drop_column("transcripts", "draft_start_operation_id")
    op.drop_column("transcripts", "source_revision")
