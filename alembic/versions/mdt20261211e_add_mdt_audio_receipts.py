"""add durable MDT source audio receipts

Revision ID: mdt20261211e
Revises: mdt20261211d
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211e"
down_revision = "mdt20261211d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_audio_receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capture_epoch", sa.BigInteger(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("first_sample_offset", sa.BigInteger(), nullable=False),
        sa.Column("sample_count", sa.Integer(), nullable=False),
        sa.Column("timeline_sample_rate", sa.Integer(), nullable=False),
        sa.Column("timing_spans_json", sa.JSON(), nullable=False),
        sa.Column("gap_json", sa.JSON(), nullable=True),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("source_audio_size_bytes", sa.Integer(), nullable=False),
        sa.Column("source_audio_duration_seconds", sa.Float(), nullable=False),
        sa.Column("ingestion_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("capture_epoch >= 1", name="ck_mdt_audio_receipts_epoch_positive"),
        sa.CheckConstraint("sequence_no >= 0", name="ck_mdt_audio_receipts_sequence_nonnegative"),
        sa.CheckConstraint("first_sample_offset >= 0", name="ck_mdt_audio_receipts_sample_offset_nonnegative"),
        sa.CheckConstraint("sample_count > 0", name="ck_mdt_audio_receipts_sample_count_positive"),
        sa.CheckConstraint("timeline_sample_rate = 16000", name="ck_mdt_audio_receipts_timeline_rate"),
        sa.CheckConstraint("source_audio_size_bytes > 0", name="ck_mdt_audio_receipts_audio_size_positive"),
        sa.CheckConstraint("source_audio_duration_seconds > 0", name="ck_mdt_audio_receipts_duration_positive"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_audio_receipts_source_meeting",
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_job_id"], ["transcript_ingestion_jobs.id"],
            ondelete="SET NULL", name="fk_mdt_audio_receipts_ingestion_job",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "capture_epoch", "sequence_no", name="uq_mdt_audio_receipts_source_epoch_sequence"),
        sa.UniqueConstraint("ingestion_job_id", name="uq_mdt_audio_receipts_ingestion_job"),
    )
    op.create_index("ix_mdt_audio_receipts_meeting_created", "mdt_audio_receipts", ["meeting_id", "created_at"])
    op.create_index("ix_mdt_audio_receipts_source_epoch", "mdt_audio_receipts", ["source_id", "capture_epoch", "sequence_no"])


def downgrade() -> None:
    op.drop_index("ix_mdt_audio_receipts_source_epoch", table_name="mdt_audio_receipts")
    op.drop_index("ix_mdt_audio_receipts_meeting_created", table_name="mdt_audio_receipts")
    op.drop_table("mdt_audio_receipts")
