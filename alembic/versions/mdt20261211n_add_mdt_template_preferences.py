"""add owner-managed MDT meeting and patient template preferences

Revision ID: mdt20261211n
Revises: mdt20261211m
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211n"
down_revision = "mdt20261211m"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mdt_meeting_template_preferences",
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("template_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE",
            name="fk_mdt_meeting_template_preference_meeting",
        ),
        sa.PrimaryKeyConstraint("meeting_id", name="pk_mdt_meeting_template_preferences"),
    )
    op.create_table(
        "mdt_patient_template_preferences",
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selection_mode", sa.String(length=16), server_default="inherit", nullable=False),
        sa.Column("template_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "selection_mode IN ('inherit', 'selected')",
            name="ck_mdt_patient_template_preference_mode",
        ),
        sa.CheckConstraint(
            "(selection_mode = 'inherit' AND template_id IS NULL) OR "
            "(selection_mode = 'selected' AND template_id IS NOT NULL)",
            name="ck_mdt_patient_template_preference_template_shape",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id", "meeting_id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            ondelete="CASCADE",
            name="fk_mdt_patient_template_preference_patient_meeting",
        ),
        sa.PrimaryKeyConstraint(
            "meeting_id", "patient_id", name="pk_mdt_patient_template_preferences",
        ),
    )


def downgrade() -> None:
    op.drop_table("mdt_patient_template_preferences")
    op.drop_table("mdt_meeting_template_preferences")
