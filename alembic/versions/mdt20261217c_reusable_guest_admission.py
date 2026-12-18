"""Reusable MDT invitations, optional PIN and guest role selection."""
from alembic import op
import sqlalchemy as sa

revision = "mdt20261217c"
down_revision = "mdt20261217b"
branch_labels = depends_on = None


def upgrade() -> None:
    op.add_column("mdt_invitations", sa.Column("token_encrypted", sa.Text(), nullable=True))
    op.add_column("mdt_invitations", sa.Column("require_pin", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("mdt_invitations", sa.Column("pin_digest", sa.String(length=64), nullable=True))
    op.add_column("mdt_invitations", sa.Column("pin_encrypted", sa.Text(), nullable=True))
    op.add_column("mdt_waiting_entries", sa.Column("role_id", sa.Uuid(), nullable=True))
    op.alter_column("mdt_waiting_entries", "display_name_encrypted", existing_type=sa.Text(), nullable=True)
    op.create_foreign_key(
        "fk_mdt_waiting_role_meeting", "mdt_waiting_entries", "mdt_meeting_roles",
        ["role_id", "meeting_id"], ["id", "meeting_id"], ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_mdt_invitation_pin_fields",
        "mdt_invitations",
        "(require_pin = false AND pin_digest IS NULL AND pin_encrypted IS NULL) "
        "OR (require_pin = true AND pin_digest IS NOT NULL AND pin_encrypted IS NOT NULL)",
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM mdt_invitations WHERE token_encrypted IS NOT NULL "
        "OR require_pin OR pin_digest IS NOT NULL OR pin_encrypted IS NOT NULL) "
        "OR EXISTS (SELECT 1 FROM mdt_waiting_entries WHERE role_id IS NOT NULL "
        "OR display_name_encrypted IS NULL)"
    )):
        raise RuntimeError("Cannot discard reusable MDT invitations or guest roles")
    op.drop_constraint("ck_mdt_invitation_pin_fields", "mdt_invitations", type_="check")
    op.drop_constraint("fk_mdt_waiting_role_meeting", "mdt_waiting_entries", type_="foreignkey")
    op.alter_column("mdt_waiting_entries", "display_name_encrypted", existing_type=sa.Text(), nullable=False)
    op.drop_column("mdt_waiting_entries", "role_id")
    for column in ("pin_encrypted", "pin_digest", "require_pin", "token_encrypted"):
        op.drop_column("mdt_invitations", column)
