"""Add deployment-wide public NICE metadata cache.

Revision ID: a03e6c9d1f42
Revises: 9f2e5b8d0c31
"""
import sqlalchemy as sa
from alembic import op

revision = "a03e6c9d1f42"
down_revision = "9f2e5b8d0c31"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "nice_reference_search_cache",
        sa.Column("query_key", sa.String(160), primary_key=True),
        sa.Column("references_json", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("nice_reference_search_cache")
