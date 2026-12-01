"""Add durable clinician team transfer and capture activity metadata."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "17a8b9c0d1e2"
down_revision = "05e6f7a8b9c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("last_team_transfer_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("uq_template_suggestion_jobs_transcript", "template_suggestion_jobs", type_="unique")
    op.create_index("ix_template_suggestion_jobs_transcript", "template_suggestion_jobs", ["transcript_id"], unique=False)

    op.create_table(
        "team_transfer_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requested_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True),
        sa.Column("destination_team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True),
        sa.Column("destination_role", sa.String(16), nullable=False),
        sa.Column("force", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("approval_description_encrypted", sa.Text(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="waiting"),
        sa.Column("blocker_code", sa.String(32), nullable=True),
        sa.Column("old_team_name", sa.String(255), nullable=False),
        sa.Column("new_team_name", sa.String(255), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notice_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('waiting', 'completed', 'cancelled', 'failed')", name="ck_team_transfer_requests_status"),
        sa.CheckConstraint("destination_role IN ('user', 'leader')", name="ck_team_transfer_requests_destination_role"),
        sa.CheckConstraint("blocker_code IS NULL OR blocker_code IN ('active_capture', 'failed_capture_work', 'provider_work', 'source_writes', 'open_split_review', 'split_intent_pending')", name="ck_team_transfer_requests_blocker"),
    )
    op.create_index(
        "uq_team_transfer_requests_owner_waiting",
        "team_transfer_requests",
        ["owner_user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'waiting'"),
    )
    op.create_index("ix_team_transfer_requests_work", "team_transfer_requests", ["status", "updated_at"])

    op.create_table(
        "consultation_former_teams",
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("transcripts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="RESTRICT"), primary_key=True),
    )
    op.create_index("ix_consultation_former_teams_team", "consultation_former_teams", ["team_id"], unique=False)

    op.create_table(
        "capture_activity_leases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_capture_activity_leases_owner_expiry", "capture_activity_leases", ["owner_user_id", "lease_expires_at"], unique=False)
    op.create_index("ix_capture_activity_leases_transcript", "capture_activity_leases", ["transcript_id"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    protected_counts = {
        "team_transfer_requests": bind.execute(sa.text("SELECT count(*) FROM team_transfer_requests")).scalar_one(),
        "consultation_former_teams": bind.execute(sa.text("SELECT count(*) FROM consultation_former_teams")).scalar_one(),
        "capture_activity_leases": bind.execute(sa.text("SELECT count(*) FROM capture_activity_leases")).scalar_one(),
        "transferred_transcripts": bind.execute(sa.text("SELECT count(*) FROM transcripts WHERE last_team_transfer_at IS NOT NULL")).scalar_one(),
    }
    populated = [name for name, count in protected_counts.items() if count]
    duplicate_suggestions = bind.execute(sa.text(
        "SELECT transcript_id FROM template_suggestion_jobs GROUP BY transcript_id HAVING count(*) > 1 LIMIT 1"
    )).first()
    if populated or duplicate_suggestions:
        reason = ", ".join(populated + (["multiple_template_suggestion_jobs"] if duplicate_suggestions else []))
        raise RuntimeError(f"Cannot downgrade clinician team transfer schema while dependent data exists: {reason}")

    op.drop_index("ix_capture_activity_leases_transcript", table_name="capture_activity_leases")
    op.drop_index("ix_capture_activity_leases_owner_expiry", table_name="capture_activity_leases")
    op.drop_table("capture_activity_leases")
    op.drop_index("ix_consultation_former_teams_team", table_name="consultation_former_teams")
    op.drop_table("consultation_former_teams")
    op.drop_index("ix_team_transfer_requests_work", table_name="team_transfer_requests")
    op.drop_index("uq_team_transfer_requests_owner_waiting", table_name="team_transfer_requests")
    op.drop_table("team_transfer_requests")
    op.drop_index("ix_template_suggestion_jobs_transcript", table_name="template_suggestion_jobs")
    op.create_unique_constraint("uq_template_suggestion_jobs_transcript", "template_suggestion_jobs", ["transcript_id"])
    op.drop_column("transcripts", "last_team_transfer_at")
