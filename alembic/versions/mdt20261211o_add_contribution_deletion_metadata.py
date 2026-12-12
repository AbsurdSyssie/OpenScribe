"""add content-free MDT contribution deletion metadata

Revision ID: mdt20261211o
Revises: mdt20261211n
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211o"
down_revision = "mdt20261211n"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_mdt_audio_receipts_id_source_meeting", "mdt_audio_receipts",
        ["id", "source_id", "meeting_id"],
    )
    op.create_table(
        "mdt_contribution_deletions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selection_digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "selection_digest ~ '^[0-9a-f]{64}$'",
            name="ck_mdt_contribution_deletion_digest_hex",
        ),
        sa.ForeignKeyConstraint(
            ["meeting_id", "transcript_id"], ["mdt_meetings.id", "mdt_meetings.transcript_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_deletion_meeting_root",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_contribution_deletions"),
        sa.UniqueConstraint("id", "transcript_id", "meeting_id", name="uq_mdt_contribution_deletion_id_scope"),
        sa.UniqueConstraint("meeting_id", "request_id", name="uq_mdt_contribution_deletion_meeting_request"),
    )
    op.create_index(
        "ix_mdt_contribution_deletion_root_created", "mdt_contribution_deletions",
        ["transcript_id", "created_at"],
    )
    op.create_table(
        "mdt_contribution_erased_ranges",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("result_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "start_offset >= 0 AND end_offset > start_offset AND end_offset <= 8388608",
            name="ck_mdt_contribution_erased_range_offsets",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id", "transcript_id", "meeting_id"],
            ["mdt_contribution_deletions.id", "mdt_contribution_deletions.transcript_id", "mdt_contribution_deletions.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_range_operation_scope",
        ),
        sa.ForeignKeyConstraint(
            ["result_id", "transcript_id", "meeting_id", "source_id"],
            ["mdt_transcription_results.id", "mdt_transcription_results.transcript_id", "mdt_transcription_results.meeting_id", "mdt_transcription_results.source_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_range_result_scope",
        ),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_range_source_scope",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_contribution_erased_ranges"),
        sa.UniqueConstraint(
            "operation_id", "result_id", "start_offset", "end_offset",
            name="uq_mdt_contribution_erased_range_operation_span",
        ),
    )
    op.create_index(
        "ix_mdt_contribution_erased_range_result", "mdt_contribution_erased_ranges",
        ["result_id", "start_offset"],
    )
    op.create_table(
        "mdt_contribution_erased_audio_ranges",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("start_sample_offset", sa.Integer(), nullable=False),
        sa.Column("end_sample_offset", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "start_sample_offset >= 0 AND end_sample_offset > start_sample_offset "
            "AND end_sample_offset <= 480000",
            name="ck_mdt_contribution_erased_audio_range_offsets",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id", "transcript_id", "meeting_id"],
            ["mdt_contribution_deletions.id", "mdt_contribution_deletions.transcript_id", "mdt_contribution_deletions.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_audio_operation_scope",
        ),
        sa.ForeignKeyConstraint(
            ["receipt_id", "source_id", "meeting_id"],
            ["mdt_audio_receipts.id", "mdt_audio_receipts.source_id", "mdt_audio_receipts.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_audio_receipt_scope",
        ),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_erased_audio_source_scope",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_contribution_erased_audio_ranges"),
        sa.UniqueConstraint(
            "operation_id", "receipt_id", "start_sample_offset", "end_sample_offset",
            name="uq_mdt_contribution_erased_audio_operation_span",
        ),
    )
    op.create_index(
        "ix_mdt_contribution_erased_audio_receipt", "mdt_contribution_erased_audio_ranges",
        ["receipt_id", "start_sample_offset"],
    )
    op.create_table(
        "mdt_contribution_snapshot_warnings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["operation_id", "transcript_id", "meeting_id"],
            ["mdt_contribution_deletions.id", "mdt_contribution_deletions.transcript_id", "mdt_contribution_deletions.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_warning_operation_scope",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "transcript_id", "meeting_id"],
            ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id", "mdt_patient_source_snapshots.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_contribution_warning_snapshot_scope",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_contribution_snapshot_warnings"),
        sa.UniqueConstraint("operation_id", "snapshot_id", name="uq_mdt_contribution_snapshot_warning"),
    )
    op.create_index(
        "ix_mdt_contribution_snapshot_warning_snapshot", "mdt_contribution_snapshot_warnings",
        ["snapshot_id"],
    )


def downgrade() -> None:
    op.execute(sa.text(
        "LOCK TABLE mdt_contribution_deletions, mdt_contribution_erased_ranges, "
        "mdt_contribution_erased_audio_ranges, "
        "mdt_contribution_snapshot_warnings IN ACCESS EXCLUSIVE MODE",
    ))
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM mdt_contribution_deletions)
               OR EXISTS (SELECT 1 FROM mdt_contribution_erased_ranges)
               OR EXISTS (SELECT 1 FROM mdt_contribution_erased_audio_ranges)
               OR EXISTS (SELECT 1 FROM mdt_contribution_snapshot_warnings) THEN
                RAISE EXCEPTION 'Cannot downgrade MDT contribution deletion metadata while deletion records exist';
            END IF;
        END $$;
    """))
    op.drop_index("ix_mdt_contribution_snapshot_warning_snapshot", table_name="mdt_contribution_snapshot_warnings")
    op.drop_table("mdt_contribution_snapshot_warnings")
    op.drop_index("ix_mdt_contribution_erased_audio_receipt", table_name="mdt_contribution_erased_audio_ranges")
    op.drop_table("mdt_contribution_erased_audio_ranges")
    op.drop_index("ix_mdt_contribution_erased_range_result", table_name="mdt_contribution_erased_ranges")
    op.drop_table("mdt_contribution_erased_ranges")
    op.drop_index("ix_mdt_contribution_deletion_root_created", table_name="mdt_contribution_deletions")
    op.drop_table("mdt_contribution_deletions")
    op.drop_constraint(
        "uq_mdt_audio_receipts_id_source_meeting", "mdt_audio_receipts", type_="unique",
    )
