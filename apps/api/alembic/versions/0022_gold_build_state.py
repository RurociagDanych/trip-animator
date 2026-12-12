"""Track per-user Gold build state for the Silver-change planner."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_gold_build_state"
down_revision: str | Sequence[str] | None = "0021_reuse_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "gold_build_state",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("built_input_fingerprint", sa.Text(), nullable=True),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_class", sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_gold_build_state_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_gold_build_state")),
    )


def downgrade() -> None:
    op.drop_table("gold_build_state")
