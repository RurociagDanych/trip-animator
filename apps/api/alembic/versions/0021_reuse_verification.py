"""Store advisory reuse verification on library activities."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_reuse_verification"
down_revision: str | Sequence[str] | None = "0020_strava_sync_budget"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "vault_activities",
        sa.Column("reuse_verified_fingerprint", sa.Text(), nullable=True),
    )
    op.add_column(
        "vault_activities",
        sa.Column("reuse_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "vault_activities",
        sa.Column("reuse_verify_failed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("vault_activities", "reuse_verify_failed_at")
    op.drop_column("vault_activities", "reuse_verified_at")
    op.drop_column("vault_activities", "reuse_verified_fingerprint")
