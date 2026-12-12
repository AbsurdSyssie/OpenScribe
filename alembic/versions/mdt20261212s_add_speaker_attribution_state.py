"""Add current encrypted speaker attribution state per MDT result.

Revision ID: mdt20261212s
Revises: mdt20261212r
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261212s"
down_revision = "mdt20261212r"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_result_speaker_attributions",
        sa.Column("result_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("state_encrypted", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_mdt_result_speaker_attribution_revision_positive"),
        sa.ForeignKeyConstraint(
            ["result_id"], ["mdt_transcription_results.id"], ondelete="CASCADE",
            name="fk_mdt_result_speaker_attribution_result",
        ),
        sa.PrimaryKeyConstraint("result_id", name="pk_mdt_result_speaker_attributions"),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE mdt_result_speaker_attributions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM mdt_result_speaker_attributions) THEN
                RAISE EXCEPTION 'MDT speaker attribution state must be cleared before downgrade';
            END IF;
        END $$;
    """)
    op.drop_table("mdt_result_speaker_attributions")
