"""add bounded patient snapshot recording coverage warnings

Revision ID: mdt20261212u
Revises: mdt20261212t
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "mdt20261212u"
down_revision = "mdt20261212t"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mdt_audio_receipts", sa.Column("coverage_first_earliest_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mdt_audio_receipts", sa.Column("coverage_last_latest_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mdt_audio_receipts", sa.Column("coverage_predecessor_latest_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mdt_patient_source_snapshots", sa.Column("recording_coverage_version", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_mdt_patient_snapshot_coverage_version", "mdt_patient_source_snapshots", "recording_coverage_version IS NULL OR recording_coverage_version = 1")
    op.create_table(
        "mdt_patient_coverage_warnings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("interval_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("interval_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confidence", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('recording_gap', 'source_unavailable', 'capture_unconfirmed', 'unconfirmed_tail', 'coverage_unknown')", name="ck_mdt_patient_coverage_warning_kind"),
        sa.CheckConstraint("confidence IN ('certain', 'unknown')", name="ck_mdt_patient_coverage_warning_confidence"),
        sa.CheckConstraint("interval_start IS NULL OR interval_end IS NULL OR interval_end >= interval_start", name="ck_mdt_patient_coverage_warning_interval"),
        sa.ForeignKeyConstraint(["snapshot_id", "transcript_id", "meeting_id"], ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id", "mdt_patient_source_snapshots.meeting_id"], ondelete="CASCADE", name="fk_mdt_patient_coverage_warning_snapshot"),
        sa.ForeignKeyConstraint(["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"], ondelete="CASCADE", name="fk_mdt_patient_coverage_warning_source"),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_patient_coverage_warnings"),
        sa.UniqueConstraint("snapshot_id", "evidence_id", name="uq_mdt_patient_coverage_warning_evidence"),
    )
    op.create_index("ix_mdt_patient_coverage_warning_snapshot", "mdt_patient_coverage_warnings", ["snapshot_id", "created_at"])
    op.create_index("ix_mdt_audio_receipts_window_scope", "mdt_audio_receipts", ["capture_window_id", "source_id", "capture_epoch", "sequence_no"])
    op.create_index("ix_mdt_audio_receipts_window_first_utc", "mdt_audio_receipts", ["capture_window_id", "coverage_first_earliest_at", "sequence_no"], postgresql_where=sa.text("json_array_length(timing_spans_json) > 1"))
    op.create_index("ix_mdt_audio_receipts_window_gap_predecessor_utc", "mdt_audio_receipts", ["capture_window_id", "coverage_predecessor_latest_at", "sequence_no"], postgresql_where=sa.text("json_typeof(gap_json) = 'object'"))
    op.create_index("ix_mdt_audio_receipts_source_first_utc", "mdt_audio_receipts", ["source_id", "capture_epoch", "coverage_first_earliest_at", "sequence_no"])
    op.create_index("ix_mdt_audio_receipts_meeting_untracked_coverage", "mdt_audio_receipts", ["meeting_id", "created_at"], postgresql_where=sa.text("capture_window_id IS NULL OR coverage_first_earliest_at IS NULL OR coverage_last_latest_at IS NULL OR (json_typeof(gap_json) = 'object' AND coverage_predecessor_latest_at IS NULL)"))


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("LOCK TABLE mdt_patient_coverage_warnings, mdt_patient_source_snapshots, mdt_audio_receipts IN ACCESS EXCLUSIVE MODE")
    if (bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_patient_coverage_warnings)")).scalar()
            or bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_patient_source_snapshots WHERE recording_coverage_version IS NOT NULL)")).scalar()):
        raise RuntimeError("Refusing to drop populated MDT recording coverage evidence")
    if bind.execute(sa.text("""
        SELECT EXISTS (SELECT 1 FROM mdt_audio_receipts
            WHERE coverage_first_earliest_at IS NOT NULL
               OR coverage_last_latest_at IS NOT NULL
               OR coverage_predecessor_latest_at IS NOT NULL)
    """)).scalar():
        raise RuntimeError("Refusing to drop populated MDT receipt timing cutoff hints")
    op.drop_index("ix_mdt_audio_receipts_window_scope", table_name="mdt_audio_receipts")
    op.drop_index("ix_mdt_audio_receipts_window_first_utc", table_name="mdt_audio_receipts")
    op.drop_index("ix_mdt_audio_receipts_window_gap_predecessor_utc", table_name="mdt_audio_receipts")
    op.drop_index("ix_mdt_audio_receipts_source_first_utc", table_name="mdt_audio_receipts")
    op.drop_index("ix_mdt_audio_receipts_meeting_untracked_coverage", table_name="mdt_audio_receipts")
    for column in ("coverage_predecessor_latest_at", "coverage_last_latest_at", "coverage_first_earliest_at"):
        op.drop_column("mdt_audio_receipts", column)
    op.drop_index("ix_mdt_patient_coverage_warning_snapshot", table_name="mdt_patient_coverage_warnings")
    op.drop_table("mdt_patient_coverage_warnings")
    op.drop_constraint("ck_mdt_patient_snapshot_coverage_version", "mdt_patient_source_snapshots", type_="check")
    op.drop_column("mdt_patient_source_snapshots", "recording_coverage_version")
