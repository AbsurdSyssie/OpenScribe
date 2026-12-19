"""add session-bound TOTP enrollment proof and first-use eligibility

Revision ID: z8a9b0c1d2e3
Revises: dc6a41fe32b7
Create Date: 2026-12-10 00:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = "z8a9b0c1d2e3"
down_revision = "dc6a41fe32b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("first_use_activation_eligible", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("user_sessions", sa.Column("totp_enrollment_verified_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("user_sessions", "totp_enrollment_verified_at")
    op.drop_column("users", "first_use_activation_eligible")
