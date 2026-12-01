"""Add independent team evidence-link policy.

Revision ID: 8e1d4a7c9b20
Revises: 7ca9e231d4b0
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "8e1d4a7c9b20"
down_revision = "7ca9e231d4b0"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "team_evidence_link_policies",
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("llm_config_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("model_name", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["llm_config_id"], ["team_llm_configs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("team_id"),
    )


def downgrade():
    op.drop_table("team_evidence_link_policies")
