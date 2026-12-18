"""Freeze encrypted role attribution in patient source snapshots.

Revision ID: mdt20261217f
Revises: mdt20261217e
"""
from alembic import op
import sqlalchemy as sa

revision = "mdt20261217f"
down_revision = "mdt20261217e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mdt_patient_source_snapshots", sa.Column("attribution_style", sa.String(length=12), nullable=True))
    op.create_check_constraint(
        "ck_mdt_patient_snapshot_attribution_style", "mdt_patient_source_snapshots",
        "attribution_style IS NULL OR attribution_style IN ('role', 'role_name')",
    )
    op.add_column("mdt_patient_snapshot_segments", sa.Column(
        "attribution_revision", sa.BigInteger(), server_default="0", nullable=False,
    ))
    op.add_column("mdt_patient_snapshot_payloads", sa.Column("attribution_encrypted", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_patient_source_snapshots WHERE attribution_style IS NOT NULL)")).scalar():
        raise RuntimeError("Refusing to drop saved MDT snapshot attribution style")
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_patient_snapshot_payloads WHERE attribution_encrypted IS NOT NULL)")).scalar():
        raise RuntimeError("Refusing to drop saved MDT snapshot attribution")
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM mdt_patient_snapshot_segments WHERE attribution_revision <> 0)")).scalar():
        raise RuntimeError("Refusing to drop saved MDT snapshot attribution revisions")
    op.drop_column("mdt_patient_snapshot_payloads", "attribution_encrypted")
    op.drop_column("mdt_patient_snapshot_segments", "attribution_revision")
    op.drop_constraint("ck_mdt_patient_snapshot_attribution_style", "mdt_patient_source_snapshots", type_="check")
    op.drop_column("mdt_patient_source_snapshots", "attribution_style")
