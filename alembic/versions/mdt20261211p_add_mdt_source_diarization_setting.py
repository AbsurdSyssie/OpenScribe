"""add source-scoped MDT diarisation request

Revision ID: mdt20261211p
Revises: mdt20261211o
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = "mdt20261211p"
down_revision = "mdt20261211o"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mdt_sources",
        sa.Column("diarization_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("mdt_sources", "diarization_enabled")
