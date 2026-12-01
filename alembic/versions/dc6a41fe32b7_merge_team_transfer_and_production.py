"""Merge clinician team transfer with the deployed transcript draft lineage."""

revision = "dc6a41fe32b7"
down_revision = ("17a8b9c0d1e2", "82bad342a6e1")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Join the two independent additive schema revisions."""


def downgrade() -> None:
    """Restore the independent revision heads."""
