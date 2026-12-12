"""add receipt-bound encrypted MDT transcription results

Revision ID: mdt20261211g
Revises: mdt20261211f
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211g"
down_revision = "mdt20261211f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_transcription_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capture_epoch", sa.BigInteger(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("transcript_text_encrypted", sa.Text(), nullable=False),
        sa.Column("turns_encrypted", sa.Text(), nullable=False),
        sa.Column("content_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("capture_epoch >= 1", name="ck_mdt_transcription_results_epoch_positive"),
        sa.CheckConstraint("sequence_no >= 0", name="ck_mdt_transcription_results_sequence_nonnegative"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["receipt_id"], ["mdt_audio_receipts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ingestion_job_id"], ["transcript_ingestion_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_transcription_results_source_meeting",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("receipt_id", name="uq_mdt_transcription_results_receipt"),
        sa.UniqueConstraint("ingestion_job_id", name="uq_mdt_transcription_results_job"),
    )
    op.create_index(
        "ix_mdt_transcription_results_meeting_sequence",
        "mdt_transcription_results", ["meeting_id", "created_at", "id"],
    )
    op.create_index(
        "ix_mdt_transcription_results_source_epoch",
        "mdt_transcription_results", ["source_id", "capture_epoch", "sequence_no"],
    )


def downgrade() -> None:
    op.drop_index("ix_mdt_transcription_results_source_epoch", table_name="mdt_transcription_results")
    op.drop_index("ix_mdt_transcription_results_meeting_sequence", table_name="mdt_transcription_results")
    op.drop_table("mdt_transcription_results")
