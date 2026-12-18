"""Stable agenda labels, local role snapshots and team defaults."""
from alembic import op
import sqlalchemy as sa

revision = "mdt20261217b"
down_revision = "mdt20261217a"
branch_labels = depends_on = None


def upgrade():
    op.add_column("mdt_meetings", sa.Column("agenda_revision", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("mdt_meetings", sa.Column("next_patient_number", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("mdt_meetings", sa.Column("attribution_style", sa.String(12), nullable=False, server_default="role"))
    op.add_column("mdt_patient_agenda_entries", sa.Column("patient_number", sa.Integer()))
    op.add_column("mdt_patient_agenda_entries", sa.Column("deferred", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("UPDATE mdt_patient_agenda_entries SET patient_number = position")
    op.execute("UPDATE mdt_meetings m SET next_patient_number = (SELECT COALESCE(MAX(position), 0) + 1 FROM mdt_patient_agenda_entries p WHERE p.meeting_id = m.id)")
    op.create_unique_constraint("uq_mdt_agenda_number", "mdt_patient_agenda_entries", ["meeting_id", "patient_number"])
    op.create_table("mdt_team_roles",
        sa.Column("team_id", sa.Uuid(), sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("labels", sa.Text(), nullable=False), sa.Column("revision", sa.Integer(), nullable=False))
    op.create_table("mdt_meeting_roles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("meeting_id", sa.Uuid(), sa.ForeignKey("mdt_meetings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("label_encrypted", sa.Text(), nullable=False), sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("id", "meeting_id", name="uq_mdt_role_room"))
    op.create_index("ix_mdt_meeting_roles_meeting_id", "mdt_meeting_roles", ["meeting_id"])
    op.create_table("mdt_local_attendees",
        sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("meeting_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.Uuid(), nullable=False), sa.Column("name_encrypted", sa.Text(), nullable=False),
        sa.UniqueConstraint("id", "meeting_id", name="uq_mdt_local_room"),
        sa.ForeignKeyConstraint(["role_id", "meeting_id"], ["mdt_meeting_roles.id", "mdt_meeting_roles.meeting_id"],
                                ondelete="CASCADE", name="fk_mdt_local_role"))
    op.create_index("ix_mdt_local_attendees_meeting_id", "mdt_local_attendees", ["meeting_id"])
    op.add_column("mdt_source_roster_entries", sa.Column("local_attendee_id", sa.Uuid()))
    op.create_foreign_key("fk_mdt_roster_local", "mdt_source_roster_entries", "mdt_local_attendees",
                          ["local_attendee_id", "meeting_id"], ["id", "meeting_id"], ondelete="CASCADE")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM mdt_meeting_roles UNION ALL SELECT 1 FROM mdt_team_roles UNION ALL SELECT 1 FROM mdt_patient_agenda_entries WHERE deferred OR position <> patient_number)")):
        raise RuntimeError("Cannot discard MDT roles or changed agenda identities")
    op.drop_column("mdt_source_roster_entries", "local_attendee_id")
    for table in ("mdt_local_attendees", "mdt_meeting_roles", "mdt_team_roles"):
        op.drop_table(table)
    for name in ("deferred", "patient_number"):
        op.drop_column("mdt_patient_agenda_entries", name)
    for name in ("agenda_revision", "next_patient_number", "attribution_style"):
        op.drop_column("mdt_meetings", name)
