"""add durable MDT generation intents and switch undo metadata

Revision ID: mdt20261217d
Revises: mdt20261217c
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "mdt20261217d"
down_revision = "mdt20261217c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mdt_patient_switch_events", sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mdt_patient_switch_events", sa.Column("undo_revision", sa.BigInteger(), nullable=True))
    op.create_table(
        "mdt_generation_intents",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("switch_revision", sa.BigInteger(), nullable=False),
        sa.Column("capture_interval_order", sa.BigInteger(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=48), nullable=True),
        sa.Column("draft_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("blocked_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("switch_revision > 0", name="ck_mdt_generation_intent_switch_revision"),
        sa.CheckConstraint("state IN ('pending', 'waiting', 'held', 'claimed', 'completed', 'cancelled')", name="ck_mdt_generation_intent_state"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE", name="fk_mdt_generation_intent_meeting"),
        sa.ForeignKeyConstraint(["patient_id", "meeting_id"], ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"], ondelete="CASCADE", name="fk_mdt_generation_intent_patient_meeting"),
        sa.ForeignKeyConstraint(["draft_id"], ["generated_documents.id"], ondelete="SET NULL", name="fk_mdt_generation_intent_draft"),
        sa.ForeignKeyConstraint(["blocked_job_id"], ["transcript_ingestion_jobs.id"], ondelete="SET NULL", name="fk_mdt_generation_intent_blocked_job"),
        sa.PrimaryKeyConstraint("id", name="pk_mdt_generation_intents"),
        sa.UniqueConstraint("meeting_id", "patient_id", "switch_revision", name="uq_mdt_generation_intent_switch"),
    )
    op.create_index("ix_mdt_generation_intent_due", "mdt_generation_intents", ["state", "due_at"])


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("LOCK TABLE mdt_generation_intents, mdt_patient_switch_events IN ACCESS EXCLUSIVE MODE")
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_generation_intents)")).scalar():
        raise RuntimeError("Refusing to drop populated MDT generation intents")
    op.drop_index("ix_mdt_generation_intent_due", table_name="mdt_generation_intents")
    op.drop_table("mdt_generation_intents")
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_patient_switch_events WHERE undone_at IS NOT NULL OR undo_revision IS NOT NULL)")).scalar():
        raise RuntimeError("Refusing to drop populated MDT switch undo history")
    op.drop_column("mdt_patient_switch_events", "undo_revision")
    op.drop_column("mdt_patient_switch_events", "undone_at")
