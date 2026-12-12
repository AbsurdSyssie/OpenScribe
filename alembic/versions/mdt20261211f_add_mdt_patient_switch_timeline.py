"""add persistent MDT patient switch timeline

Revision ID: mdt20261211f
Revises: mdt20261211e
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211f"
down_revision = "mdt20261211e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_mdt_patient_agenda_id_meeting",
        "mdt_patient_agenda_entries",
        ["id", "meeting_id"],
    )
    op.create_table(
        "mdt_selection_timelines",
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selected_patient_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_event_order", sa.BigInteger(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("last_event_order > 0", name="ck_mdt_selection_timeline_order_positive"),
        sa.CheckConstraint("revision > 0", name="ck_mdt_selection_timeline_revision_positive"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["selected_patient_id", "meeting_id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            name="fk_mdt_selection_timelines_patient_meeting",
        ),
        sa.PrimaryKeyConstraint("meeting_id"),
    )
    op.create_table(
        "mdt_patient_switch_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selected_patient_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("selected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_order", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("event_order > 0", name="ck_mdt_patient_switch_event_order_positive"),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["selected_patient_id", "meeting_id"],
            ["mdt_patient_agenda_entries.id", "mdt_patient_agenda_entries.meeting_id"],
            name="fk_mdt_patient_switch_events_patient_meeting",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("meeting_id", "event_order", name="uq_mdt_patient_switch_event_order"),
    )
    op.create_index(
        "ix_mdt_patient_switch_event_timeline",
        "mdt_patient_switch_events",
        ["meeting_id", "selected_at", "event_order"],
    )


def downgrade() -> None:
    op.drop_index("ix_mdt_patient_switch_event_timeline", table_name="mdt_patient_switch_events")
    op.drop_table("mdt_patient_switch_events")
    op.drop_table("mdt_selection_timelines")
    op.drop_constraint("uq_mdt_patient_agenda_id_meeting", "mdt_patient_agenda_entries", type_="unique")
