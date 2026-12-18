"""persist MDT preparation, review and guest suspension lifecycle

Revision ID: mdt20261217a
Revises: mdt20261212u
"""
from alembic import op
import sqlalchemy as sa

revision = "mdt20261217a"
down_revision = "mdt20261212u"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mdt_meetings", sa.Column("is_new_room", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("mdt_meetings", sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mdt_meetings", sa.Column("review_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mdt_meetings", sa.Column("revision", sa.BigInteger(), server_default="0", nullable=False))
    op.execute("UPDATE mdt_meetings SET opened_at = created_at WHERE opened_at IS NULL")
    op.add_column("mdt_control_states", sa.Column("guests_suspended", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("mdt_control_states", sa.Column("revision", sa.BigInteger(), server_default="0", nullable=False))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_meetings WHERE is_new_room OR review_started_at IS NOT NULL OR revision > 0)")).scalar():
        raise RuntimeError("Refusing to discard MDT meeting lifecycle state")
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_control_states WHERE guests_suspended OR revision > 0)")).scalar():
        raise RuntimeError("Refusing to discard MDT control lifecycle state")
    op.drop_column("mdt_control_states", "revision")
    op.drop_column("mdt_control_states", "guests_suspended")
    op.drop_column("mdt_meetings", "revision")
    op.drop_column("mdt_meetings", "review_started_at")
    op.drop_column("mdt_meetings", "opened_at")
    op.drop_column("mdt_meetings", "is_new_room")
