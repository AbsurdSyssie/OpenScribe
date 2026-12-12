"""add MDT meeting and agenda roots

Revision ID: mdt20261211a
Revises: dc6a41fe32b7
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211a"
down_revision = "dc6a41fe32b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("is_mdt", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_table(
        "mdt_meetings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name_encrypted", sa.Text(), nullable=False),
        sa.Column("date_encrypted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('open', 'closed')", name="ck_mdt_meetings_status"),
        sa.CheckConstraint("(status = 'open' AND closed_at IS NULL) OR (status = 'closed' AND closed_at IS NOT NULL)", name="ck_mdt_meetings_closed_at"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("transcript_id", name="uq_mdt_meetings_transcript"),
    )
    op.create_table(
        "mdt_patient_agenda_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("meeting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("patient_name_encrypted", sa.Text(), nullable=False),
        sa.Column("hospital_id_encrypted", sa.Text(), nullable=True),
        sa.Column("nhs_number_encrypted", sa.Text(), nullable=True),
        sa.Column("date_of_birth_encrypted", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["meeting_id"], ["mdt_meetings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("meeting_id", "position", name="uq_mdt_patient_agenda_position"),
    )


def downgrade() -> None:
    op.drop_table("mdt_patient_agenda_entries")
    op.drop_table("mdt_meetings")
    op.drop_column("transcripts", "is_mdt")
