"""Merge clinician team transfer and transcript draft revisions."""

revision = "28b9c0d1e2f3"
down_revision = ("17a8b9c0d1e2", "06f7a8b9c0d1")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join the two independent additive schema revisions."""


def downgrade() -> None:
    """Restore the independent revision heads."""
