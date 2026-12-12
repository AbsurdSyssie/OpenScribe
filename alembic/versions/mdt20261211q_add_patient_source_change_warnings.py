"""Add content-free MDT patient source-change warning metadata.

Revision ID: mdt20261211q
Revises: mdt20261211p
"""
from alembic import op
import sqlalchemy as sa


revision = "mdt20261211q"
down_revision = "mdt20261211p"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mdt_patient_agenda_entries",
        sa.Column("source_change_revision", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_mdt_patient_agenda_source_change_revision_nonnegative",
        "mdt_patient_agenda_entries",
        "source_change_revision >= 0",
    )
    op.add_column(
        "mdt_patient_source_snapshots",
        sa.Column("patient_source_change_revision", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "mdt_patient_source_snapshots",
        sa.Column("patient_assignment_changed", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_check_constraint(
        "ck_mdt_patient_source_snapshot_change_revision_nonnegative",
        "mdt_patient_source_snapshots",
        "patient_source_change_revision IS NULL OR patient_source_change_revision >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_mdt_patient_source_snapshot_change_revision_nonnegative",
        "mdt_patient_source_snapshots", type_="check",
    )
    op.drop_column("mdt_patient_source_snapshots", "patient_assignment_changed")
    op.drop_column("mdt_patient_source_snapshots", "patient_source_change_revision")
    op.drop_constraint(
        "ck_mdt_patient_agenda_source_change_revision_nonnegative",
        "mdt_patient_agenda_entries", type_="check",
    )
    op.drop_column("mdt_patient_agenda_entries", "source_change_revision")
