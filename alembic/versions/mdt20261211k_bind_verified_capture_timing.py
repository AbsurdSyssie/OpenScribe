"""bind MDT receipt spans to server-verified capture timing

Revision ID: mdt20261211k
Revises: mdt20261211j
Create Date: 2026-12-11 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "mdt20261211k"
down_revision = "mdt20261211j"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mdt_control_states",
        sa.Column("recording_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "mdt_audio_receipts",
        sa.Column("timing_evidence_json", postgresql.JSON(), nullable=True),
    )
    op.add_column(
        "mdt_audio_receipts",
        sa.Column("timing_evidence_fingerprint", sa.String(length=64), nullable=True),
    )
    # json_build_object avoids SQLAlchemy text bind parsing of the JSON `:1`
    # fragment and emits identically in offline and online Alembic modes.
    op.execute(sa.text(
        "UPDATE mdt_audio_receipts "
        "SET timing_evidence_json = json_build_object('version', 1, 'status', 'unverified_legacy') "
        "WHERE timing_evidence_json IS NULL"
    ))
    op.alter_column("mdt_audio_receipts", "timing_evidence_json", nullable=False)
    op.create_check_constraint(
        "ck_mdt_audio_receipts_timing_evidence_object", "mdt_audio_receipts",
        "json_typeof(timing_evidence_json) = 'object'",
    )
    op.create_check_constraint(
        "ck_mdt_audio_receipts_timing_fingerprint_length", "mdt_audio_receipts",
        "timing_evidence_fingerprint IS NULL OR length(timing_evidence_fingerprint) = 64",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_mdt_audio_receipts_timing_evidence_object", "mdt_audio_receipts", type_="check",
    )
    op.drop_constraint(
        "ck_mdt_audio_receipts_timing_fingerprint_length", "mdt_audio_receipts", type_="check",
    )
    op.drop_column("mdt_audio_receipts", "timing_evidence_fingerprint")
    op.drop_column("mdt_audio_receipts", "timing_evidence_json")
    op.drop_column("mdt_control_states", "recording_started_at")
