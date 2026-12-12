"""Bind MDT deletion receipts to their pending audio cleanup jobs.

Revision ID: mdt20261212r
Revises: mdt20261211q
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261212r"
down_revision = "mdt20261211q"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_contribution_audio_cleanup_links",
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cleanup_job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("operation_id", "cleanup_job_id", name="pk_mdt_contribution_audio_cleanup_links"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["mdt_contribution_deletions.id"],
            ondelete="CASCADE", name="fk_mdt_contribution_cleanup_operation",
        ),
        sa.ForeignKeyConstraint(
            ["cleanup_job_id"], ["transcript_audio_cleanup_jobs.id"],
            ondelete="CASCADE", name="fk_mdt_contribution_cleanup_job",
        ),
    )
    op.create_index(
        "ix_mdt_contribution_cleanup_job", "mdt_contribution_audio_cleanup_links", ["cleanup_job_id"],
    )


def downgrade() -> None:
    # Removing the mapping while cleanup is pending would make deletion replay
    # falsely report completion. Leave the durable cleanup jobs independent.
    op.execute("LOCK TABLE mdt_contribution_audio_cleanup_links IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM mdt_contribution_audio_cleanup_links) THEN
                RAISE EXCEPTION 'MDT contribution audio cleanup must finish before downgrade';
            END IF;
        END $$;
    """)
    op.drop_index("ix_mdt_contribution_cleanup_job", table_name="mdt_contribution_audio_cleanup_links")
    op.drop_table("mdt_contribution_audio_cleanup_links")
