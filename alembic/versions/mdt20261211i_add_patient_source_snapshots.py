"""add patient source snapshots for MDT drafts

Revision ID: mdt20261211i
Revises: mdt20261211h
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211i"
down_revision = "mdt20261211h"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_mdt_meetings_id_transcript", "mdt_meetings", ["id", "transcript_id"])
    op.create_unique_constraint(
        "uq_mdt_transcription_results_scope_source", "mdt_transcription_results",
        ["id", "transcript_id", "meeting_id", "source_id"],
    )
    op.create_unique_constraint("uq_transcript_versions_id_root", "transcript_versions", ["id", "transcript_id"])

    op.create_table(
        "mdt_patient_source_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_revision", sa.BigInteger(), nullable=False),
        sa.Column("source_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("source_revision >= 0", name="ck_mdt_patient_source_snapshot_revision_nonnegative"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["meeting_id", "transcript_id"], ["mdt_meetings.id", "mdt_meetings.transcript_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_meeting_root",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id", "meeting_id"], ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_patient_meeting",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "transcript_id", name="uq_mdt_patient_source_snapshot_id_root"),
        sa.UniqueConstraint("id", "transcript_id", "meeting_id", name="uq_mdt_patient_source_snapshot_id_scope"),
    )
    op.create_index(
        "ix_mdt_patient_source_snapshot_patient_created", "mdt_patient_source_snapshots", ["patient_id", "created_at"],
    )
    op.create_table(
        "mdt_patient_snapshot_segments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("result_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("segment_order", sa.Integer(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("assignment_revision", sa.BigInteger(), nullable=False),
        sa.Column("source_segment_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("segment_order >= 0 AND segment_order < 100000", name="ck_mdt_patient_snapshot_segment_order_bounded"),
        sa.CheckConstraint("start_offset >= 0 AND end_offset > start_offset AND end_offset <= 8388608", name="ck_mdt_patient_snapshot_segment_offsets"),
        sa.CheckConstraint("assignment_revision >= 0", name="ck_mdt_patient_snapshot_segment_assignment_revision"),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "transcript_id", "meeting_id"],
            ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id", "mdt_patient_source_snapshots.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_segment_snapshot_scope",
        ),
        sa.ForeignKeyConstraint(
            ["result_id", "transcript_id", "meeting_id", "source_id"],
            ["mdt_transcription_results.id", "mdt_transcription_results.transcript_id", "mdt_transcription_results.meeting_id", "mdt_transcription_results.source_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_segment_result_scope",
        ),
        sa.ForeignKeyConstraint(
            ["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"],
            ondelete="CASCADE", name="fk_mdt_patient_snapshot_segment_source_scope",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("snapshot_id", "segment_order", name="uq_mdt_patient_snapshot_segment_order"),
    )
    op.create_index("ix_mdt_patient_snapshot_segment_result", "mdt_patient_snapshot_segments", ["result_id"])
    op.create_table(
        "mdt_patient_snapshot_payloads",
        sa.Column("segment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("payload_encrypted", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["segment_id"], ["mdt_patient_snapshot_segments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("segment_id"),
    )

    op.alter_column("generated_documents", "transcript_version_id", existing_type=postgresql.UUID(as_uuid=True), nullable=True)
    op.add_column("generated_documents", sa.Column("mdt_patient_source_snapshot_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_check_constraint(
        "ck_generated_documents_exactly_one_source", "generated_documents",
        "(transcript_version_id IS NOT NULL AND mdt_patient_source_snapshot_id IS NULL) OR "
        "(transcript_version_id IS NULL AND mdt_patient_source_snapshot_id IS NOT NULL)",
    )
    op.create_foreign_key(
        "fk_generated_documents_transcript_version_root", "generated_documents", "transcript_versions",
        ["transcript_version_id", "transcript_id"], ["id", "transcript_id"],
    )
    op.create_foreign_key(
        "fk_generated_documents_mdt_snapshot_root", "generated_documents", "mdt_patient_source_snapshots",
        ["mdt_patient_source_snapshot_id", "transcript_id"], ["id", "transcript_id"], ondelete="CASCADE",
    )
    op.create_index("ix_generated_documents_mdt_patient_source_snapshot", "generated_documents", ["mdt_patient_source_snapshot_id"])


def downgrade() -> None:
    # Exclusive locks close the check/drop race. Both statements are emitted
    # by offline Alembic too, so the guard stays effective in generated SQL.
    op.execute(sa.text(
        "LOCK TABLE generated_documents, mdt_patient_source_snapshots IN ACCESS EXCLUSIVE MODE",
    ))
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM generated_documents WHERE mdt_patient_source_snapshot_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM mdt_patient_source_snapshots) THEN
                RAISE EXCEPTION 'Cannot downgrade MDT source snapshots while MDT generated documents exist';
            END IF;
        END $$;
    """))
    op.drop_index("ix_generated_documents_mdt_patient_source_snapshot", table_name="generated_documents")
    op.drop_constraint("fk_generated_documents_mdt_snapshot_root", "generated_documents", type_="foreignkey")
    op.drop_constraint("fk_generated_documents_transcript_version_root", "generated_documents", type_="foreignkey")
    op.drop_constraint("ck_generated_documents_exactly_one_source", "generated_documents", type_="check")
    op.drop_column("generated_documents", "mdt_patient_source_snapshot_id")
    op.alter_column("generated_documents", "transcript_version_id", existing_type=postgresql.UUID(as_uuid=True), nullable=False)
    op.drop_table("mdt_patient_snapshot_payloads")
    op.drop_index("ix_mdt_patient_snapshot_segment_result", table_name="mdt_patient_snapshot_segments")
    op.drop_table("mdt_patient_snapshot_segments")
    op.drop_index("ix_mdt_patient_source_snapshot_patient_created", table_name="mdt_patient_source_snapshots")
    op.drop_table("mdt_patient_source_snapshots")
    op.drop_constraint("uq_transcript_versions_id_root", "transcript_versions", type_="unique")
    op.drop_constraint("uq_mdt_transcription_results_scope_source", "mdt_transcription_results", type_="unique")
    op.drop_constraint("uq_mdt_meetings_id_transcript", "mdt_meetings", type_="unique")
