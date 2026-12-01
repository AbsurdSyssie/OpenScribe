"""Add durable evidence link jobs and distinct quota attempt kind.

Revision ID: 9f2e5b8d0c31
Revises: 8e1d4a7c9b20
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "9f2e5b8d0c31"
down_revision = "8e1d4a7c9b20"
branch_labels = None
depends_on = None

# Mirror the ProviderAttempt constraint, preserving all existing cases.
_SETTLEMENT = (
    "((settlement_basis = 'reported' AND resource = 'tokens' AND reported_total_tokens = settled_units) OR "
    "(settlement_basis = 'measured' AND resource = 'audio_seconds' AND measured_audio_seconds > 0) OR "
    "(settlement_basis = 'conservative_unknown' AND resource = 'tokens' AND reported_total_tokens IS NULL "
    "AND settled_units = reserved_units AND outcome = 'unknown') OR "
    "(settlement_basis = 'timeout_waived' AND resource = 'tokens' AND attempt_kind IN "
    "('llm_generation', 'llm_hallucination_check', 'llm_template_suggestion', 'llm_evidence_links', "
    "'consultation_split_analysis', 'consultation_split_generation', 'consultation_split_verification') "
    "AND settled_units = 0 AND outcome = 'unknown') OR "
    "(settlement_basis = 'stream_authorized' AND resource = 'audio_seconds' "
    "AND attempt_kind = 'stt_deepgram_live_stream' AND measured_audio_seconds IS NULL "
    "AND settled_units = reserved_units AND outcome = 'unknown') OR "
    "(settlement_basis = 'stream_measured' AND resource = 'audio_seconds' "
    "AND attempt_kind = 'stt_deepgram_live_stream' AND measured_audio_seconds IS NULL "
    "AND stream_authorized_samples IS NOT NULL AND settled_units = ((stream_authorized_samples + 15999) / 16000) "
    "AND outcome = 'succeeded') OR settlement_basis IS NULL) IS TRUE"
)


def upgrade():
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE attemptkind ADD VALUE IF NOT EXISTS 'llm_evidence_links'")
    op.drop_constraint("ck_provider_attempts_settlement_basis_shape", "provider_attempts", type_="check")
    op.create_check_constraint("ck_provider_attempts_settlement_basis_shape", "provider_attempts", _SETTLEMENT)
    op.create_table(
        "evidence_link_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("checkpoint", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source_encrypted", sa.Text(), nullable=True),
        sa.Column("result_encrypted", sa.Text(), nullable=True),
        sa.Column("llm_config_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("model_name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(128), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["llm_config_id"], ["team_llm_configs.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("transcript_id", "checkpoint", name="uq_evidence_link_job_checkpoint"),
        sa.CheckConstraint("checkpoint IN ('minute_1', 'minute_5', 'complete')", name="ck_evidence_link_checkpoint"),
        sa.CheckConstraint("status IN ('queued', 'preparing', 'submitted', 'completed', 'failed', 'cancelled')", name="ck_evidence_link_status"),
    )
    op.create_index("ix_evidence_link_jobs_queue", "evidence_link_jobs", ["status", "created_at"])


def downgrade():
    op.drop_table("evidence_link_jobs")
    # Preserve the append-only enum and expanded settlement constraint so
    # historical quota accounting remains valid. Do not delete usage records.
