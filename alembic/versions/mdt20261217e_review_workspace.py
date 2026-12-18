"""add revision-bound MDT review markers and review focus

Revision ID: mdt20261217e
Revises: mdt20261217d
"""
from alembic import op
import sqlalchemy as sa

revision = "mdt20261217e"
down_revision = "mdt20261217d"
branch_labels = depends_on = None


def upgrade() -> None:
    op.add_column("generated_documents", sa.Column(
        "mdt_content_revision", sa.Integer(), nullable=False, server_default="1",
    ))
    op.add_column("generated_documents", sa.Column("mdt_reviewed_revision", sa.Integer(), nullable=True))
    op.add_column("generated_documents", sa.Column("mdt_copied_revision", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_generated_documents_mdt_review_revisions", "generated_documents",
        "mdt_content_revision >= 1 AND "
        "(mdt_reviewed_revision IS NULL OR mdt_reviewed_revision <= mdt_content_revision) AND "
        "(mdt_copied_revision IS NULL OR mdt_copied_revision <= mdt_content_revision)",
    )
    op.add_column("mdt_meetings", sa.Column("review_focus_patient_id", sa.Uuid(), nullable=True))
    op.add_column("mdt_meetings", sa.Column(
        "review_focus_revision", sa.BigInteger(), nullable=False, server_default="0",
    ))
    op.create_foreign_key(
        "fk_mdt_meetings_review_focus_patient", "mdt_meetings", "mdt_patient_agenda_entries",
        ["review_focus_patient_id", "id"], ["id", "meeting_id"], ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_mdt_meetings_review_focus_revision", "mdt_meetings", "review_focus_revision >= 0",
    )
    op.alter_column("generated_documents", "mdt_content_revision", server_default=None)
    op.alter_column("mdt_meetings", "review_focus_revision", server_default=None)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM generated_documents WHERE mdt_reviewed_revision IS NOT NULL "
        "OR mdt_copied_revision IS NOT NULL OR mdt_content_revision <> 1) "
        "OR EXISTS (SELECT 1 FROM mdt_meetings WHERE review_focus_patient_id IS NOT NULL "
        "OR review_focus_revision <> 0)"
    )):
        raise RuntimeError("Refusing to discard MDT review markers or focus")
    op.drop_constraint("ck_mdt_meetings_review_focus_revision", "mdt_meetings", type_="check")
    op.drop_constraint("fk_mdt_meetings_review_focus_patient", "mdt_meetings", type_="foreignkey")
    op.drop_column("mdt_meetings", "review_focus_revision")
    op.drop_column("mdt_meetings", "review_focus_patient_id")
    op.drop_constraint("ck_generated_documents_mdt_review_revisions", "generated_documents", type_="check")
    for column in ("mdt_copied_revision", "mdt_reviewed_revision", "mdt_content_revision"):
        op.drop_column("generated_documents", column)
