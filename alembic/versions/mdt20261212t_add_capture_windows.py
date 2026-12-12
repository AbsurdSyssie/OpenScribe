"""add bounded MDT capture-window lifecycle evidence

Revision ID: mdt20261212t
Revises: mdt20261212s
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "mdt20261212t"
down_revision = "mdt20261212s"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mdt_meetings", sa.Column("capture_coverage_version", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_mdt_meetings_capture_coverage_version", "mdt_meetings", "capture_coverage_version IS NULL OR capture_coverage_version = 1")
    op.create_table(
        "mdt_capture_windows",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capture_epoch", sa.BigInteger(), nullable=False),
        sa.Column("authorized_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_receipt_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("last_receipt_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("first_sequence_no", sa.Integer(), nullable=True),
        sa.Column("last_sequence_no", sa.Integer(), nullable=True),
        sa.Column("first_sample_offset", sa.BigInteger(), nullable=True),
        sa.Column("last_sample_end", sa.BigInteger(), nullable=True),
        sa.Column("first_frame", sa.BigInteger(), nullable=True),
        sa.Column("last_frame", sa.BigInteger(), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("clock_regressed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("terminal_reason", sa.String(length=24), nullable=True),
        sa.Column("finalization_outcome", sa.String(length=16), nullable=True),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("capture_epoch >= 1", name="ck_mdt_capture_windows_epoch"),
        sa.CheckConstraint("authorized_at <= ended_at OR ended_at IS NULL OR clock_regressed", name="ck_mdt_capture_windows_end_order"),
        sa.CheckConstraint("terminal_reason IS NULL OR terminal_reason IN ('reconnected','paused','stopped','completed','closed','host_disconnected','muted','revoked','lease_expired','source_removed')", name="ck_mdt_capture_windows_reason"),
        sa.CheckConstraint("finalization_outcome IS NULL OR finalization_outcome IN ('confirmed','incomplete')", name="ck_mdt_capture_windows_finalization"),
        sa.CheckConstraint("(ended_at IS NULL AND end_observed_at IS NULL AND terminal_reason IS NULL AND clock_regressed = false) OR (ended_at IS NOT NULL AND end_observed_at IS NOT NULL AND terminal_reason IS NOT NULL)", name="ck_mdt_capture_windows_terminal_fields"),
        sa.CheckConstraint("NOT clock_regressed OR ended_at IS NOT NULL", name="ck_mdt_capture_windows_clock_regression_boundary"),
        sa.CheckConstraint("NOT clock_regressed OR finalization_outcome IS DISTINCT FROM 'confirmed'", name="ck_mdt_capture_windows_regressed_unconfirmed"),
        sa.CheckConstraint("finalization_outcome <> 'confirmed' OR (finalized_at IS NOT NULL AND last_receipt_id IS NOT NULL AND last_sequence_no IS NOT NULL AND last_sample_end IS NOT NULL AND last_frame IS NOT NULL)", name="ck_mdt_capture_windows_confirmed_tail"),
        sa.CheckConstraint("(first_receipt_id IS NULL AND first_sequence_no IS NULL AND first_sample_offset IS NULL AND first_frame IS NULL) OR (first_receipt_id IS NOT NULL AND first_sequence_no IS NOT NULL AND first_sample_offset IS NOT NULL AND first_frame IS NOT NULL)", name="ck_mdt_capture_windows_first_receipt_position"),
        sa.CheckConstraint("(last_receipt_id IS NULL AND last_sequence_no IS NULL AND last_sample_end IS NULL AND last_frame IS NULL) OR (last_receipt_id IS NOT NULL AND last_sequence_no IS NOT NULL AND last_sample_end IS NOT NULL AND last_frame IS NOT NULL)", name="ck_mdt_capture_windows_last_receipt_position"),
        sa.CheckConstraint("first_sequence_no IS NULL OR first_sequence_no >= 0", name="ck_mdt_capture_windows_first_sequence"),
        sa.CheckConstraint("last_sequence_no IS NULL OR last_sequence_no >= 0", name="ck_mdt_capture_windows_last_sequence"),
        sa.CheckConstraint("first_sample_offset IS NULL OR first_sample_offset >= 0", name="ck_mdt_capture_windows_first_sample"),
        sa.CheckConstraint("last_sample_end IS NULL OR last_sample_end >= 0", name="ck_mdt_capture_windows_last_sample"),
        sa.CheckConstraint("first_frame IS NULL OR first_frame >= 0", name="ck_mdt_capture_windows_first_frame"),
        sa.CheckConstraint("last_frame IS NULL OR last_frame >= 0", name="ck_mdt_capture_windows_last_frame"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE", name="fk_mdt_capture_windows_transcript"),
        sa.ForeignKeyConstraint(["meeting_id", "transcript_id"], ["mdt_meetings.id", "mdt_meetings.transcript_id"], ondelete="CASCADE", name="fk_mdt_capture_windows_meeting_root"),
        sa.ForeignKeyConstraint(["source_id", "meeting_id"], ["mdt_sources.id", "mdt_sources.meeting_id"], ondelete="CASCADE", name="fk_mdt_capture_windows_source_room"),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_capture_windows"),
        sa.UniqueConstraint("id", "source_id", "meeting_id", "capture_epoch", name="uq_mdt_capture_windows_id_scope"),
    )
    op.create_index("ix_mdt_capture_windows_source_open", "mdt_capture_windows", ["source_id", "ended_at"])
    op.create_index("ix_mdt_capture_windows_meeting", "mdt_capture_windows", ["meeting_id", "authorized_at"])
    op.add_column("mdt_audio_receipts", sa.Column("capture_window_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_mdt_audio_receipts_window_scope", "mdt_audio_receipts", "mdt_capture_windows", ["capture_window_id", "source_id", "meeting_id", "capture_epoch"], ["id", "source_id", "meeting_id", "capture_epoch"], ondelete="CASCADE")


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("LOCK TABLE mdt_capture_windows, mdt_meetings, mdt_audio_receipts IN ACCESS EXCLUSIVE MODE")
    if (bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_capture_windows)")).scalar()
            or bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_meetings WHERE capture_coverage_version IS NOT NULL)")).scalar()
            or bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_audio_receipts WHERE capture_window_id IS NOT NULL)")).scalar()):
        raise RuntimeError("Refusing to drop populated MDT capture-window evidence")
    op.drop_constraint("fk_mdt_audio_receipts_window_scope", "mdt_audio_receipts", type_="foreignkey")
    op.drop_column("mdt_audio_receipts", "capture_window_id")
    op.drop_index("ix_mdt_capture_windows_meeting", table_name="mdt_capture_windows")
    op.drop_index("ix_mdt_capture_windows_source_open", table_name="mdt_capture_windows")
    op.drop_table("mdt_capture_windows")
    op.drop_constraint("ck_mdt_meetings_capture_coverage_version", "mdt_meetings", type_="check")
    op.drop_column("mdt_meetings", "capture_coverage_version")
