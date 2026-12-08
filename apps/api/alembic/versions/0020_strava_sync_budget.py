"""Add Strava manual sync budget charges table and sync completion/failure timestamps."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020_strava_sync_budget"
down_revision: str | Sequence[str] | None = "0019_silver_replay_dead_letter"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vault_manual_sync_charges",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_vault_manual_sync_charges_user_created",
        "vault_manual_sync_charges",
        ["user_id", "created_at"],
        unique=False,
    )
    op.add_column(
        "vault_sync_states",
        sa.Column("last_completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "vault_sync_states",
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "vault_sync_states",
        sa.Column("backfill_upper_epoch", sa.BigInteger(), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE vault_sync_states "
            "SET last_completed_at = COALESCE(last_synced_at, backfill_completed_at, updated_at) "
            "WHERE status = 'completed' AND last_completed_at IS NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE vault_sync_states "
            "SET last_failed_at = COALESCE(started_at, updated_at) "
            "WHERE status = 'failed' AND last_failed_at IS NULL"
        )
    )


def downgrade() -> None:
    op.drop_column("vault_sync_states", "backfill_upper_epoch")
    op.drop_column("vault_sync_states", "last_failed_at")
    op.drop_column("vault_sync_states", "last_completed_at")
    op.drop_index(
        "ix_vault_manual_sync_charges_user_created",
        table_name="vault_manual_sync_charges",
    )
    op.drop_table("vault_manual_sync_charges")
