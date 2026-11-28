from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_weather_cache_and_sync_jobs"
down_revision: str | Sequence[str] | None = "0015_render_credits_vouchers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "weather_cache",
        sa.Column("lat_cell", sa.Float(), nullable=False),
        sa.Column("lon_cell", sa.Float(), nullable=False),
        sa.Column("hour_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("temperature_c", sa.Float(), nullable=True),
        sa.Column("wind_speed_kmh", sa.Float(), nullable=True),
        sa.Column("wind_direction_deg", sa.Float(), nullable=True),
        sa.Column("precipitation_mm", sa.Float(), nullable=True),
        sa.Column("condition", sa.String(120), nullable=True),
        sa.Column("icon", sa.String(64), nullable=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("lat_cell", "lon_cell", "hour_utc"),
    )

    op.create_table(
        "weather_stage_plans",
        sa.Column(
            "stage_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("stages.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("skip_reason", sa.String(24), nullable=True),
        sa.Column(
            "planned_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "skip_reason IS NULL OR skip_reason IN ('no_data', 'too_long', 'unreadable')",
            name="ck_weather_stage_plans_skip_reason",
        ),
    )

    op.create_table(
        "weather_stage_samples",
        sa.Column(
            "stage_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("stages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("hour_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lat_cell", sa.Float(), nullable=False),
        sa.Column("lon_cell", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("stage_id", "hour_utc"),
    )

    op.create_table(
        "weather_sync_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(24), server_default="queued", nullable=False),
        sa.Column("stages_total", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("stages_done", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "skipped_stage_ids",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_token", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name="ck_weather_sync_jobs_status",
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code IN ('quota_exhausted', 'provider_error')",
            name="ck_weather_sync_jobs_error_code",
        ),
    )
    op.create_index(
        "ix_weather_sync_jobs_project_created", "weather_sync_jobs", ["project_id", "created_at"]
    )
    op.create_index("ix_weather_sync_jobs_owner_user_id", "weather_sync_jobs", ["owner_user_id"])
    op.create_index(
        "ix_weather_sync_jobs_status_lease_created",
        "weather_sync_jobs",
        ["status", "lease_expires_at", "created_at"],
    )
    op.create_index(
        "uq_weather_sync_jobs_active_project",
        "weather_sync_jobs",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
        sqlite_where=sa.text("status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_weather_sync_jobs_active_project", table_name="weather_sync_jobs")
    op.drop_index("ix_weather_sync_jobs_status_lease_created", table_name="weather_sync_jobs")
    op.drop_index("ix_weather_sync_jobs_owner_user_id", table_name="weather_sync_jobs")
    op.drop_index("ix_weather_sync_jobs_project_created", table_name="weather_sync_jobs")
    op.drop_table("weather_sync_jobs")
    op.drop_table("weather_stage_samples")
    op.drop_table("weather_stage_plans")
    op.drop_table("weather_cache")
