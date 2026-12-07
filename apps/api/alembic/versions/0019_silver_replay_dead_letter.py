"""Track Silver replay attempts and retry timing per stage for dead-lettering and backoff."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019_silver_replay_dead_letter"
down_revision: str | Sequence[str] | None = "0018_usage_cost_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("stages") as batch:
        batch.add_column(
            sa.Column(
                "silver_replay_attempts",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch.add_column(sa.Column("silver_replay_last_error", sa.Text(), nullable=True))
        batch.add_column(sa.Column("silver_replay_failed_etl_version", sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column("silver_replay_dead_lettered_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("silver_replay_next_attempt_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("silver_replay_leased_until", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column(
                "silver_replay_deferrals",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("stages") as batch:
        batch.drop_column("silver_replay_deferrals")
        batch.drop_column("silver_replay_leased_until")
        batch.drop_column("silver_replay_next_attempt_at")
        batch.drop_column("silver_replay_dead_lettered_at")
        batch.drop_column("silver_replay_failed_etl_version")
        batch.drop_column("silver_replay_last_error")
        batch.drop_column("silver_replay_attempts")
