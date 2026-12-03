from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_usage_cost_events"
down_revision: str | Sequence[str] | None = "0017_backfill_stage_bboxes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

_PROJECT_COST_SUMMARY_VIEW = """
CREATE VIEW v_project_cost_summary AS
SELECT
    project_id,
    COUNT(*) FILTER (WHERE cost_category = 'render_compute') AS render_count,
    COUNT(*) FILTER (
        WHERE cost_category = 'render_compute' AND terminal_status = 'succeeded'
    ) AS render_succeeded_count,
    COUNT(*) FILTER (
        WHERE cost_category = 'render_compute' AND terminal_status = 'failed'
    ) AS render_failed_count,
    COUNT(*) FILTER (
        WHERE cost_category = 'render_compute' AND terminal_status = 'cancelled'
    ) AS render_cancelled_count,
    COUNT(*) FILTER (
        WHERE cost_category = 'render_compute' AND is_cache_hit
    ) AS render_cache_hit_count,
    COALESCE(
        SUM(cost_usd) FILTER (WHERE cost_category = 'render_compute'), 0
    ) AS render_compute_cost_usd,
    COUNT(*) FILTER (WHERE cost_category = 'weather_sync') AS weather_sync_count,
    COALESCE(
        SUM(cost_usd) FILTER (WHERE cost_category = 'weather_sync'), 0
    ) AS weather_cost_usd,
    COALESCE(SUM(cost_usd), 0) AS total_cost_usd,
    COALESCE(SUM(credits_charged), 0) AS total_credits_charged,
    MIN(occurred_at) AS first_event_at,
    MAX(occurred_at) AS last_event_at
FROM usage_cost_events
GROUP BY project_id
"""

_RENDER_WITH_WEATHER_VIEW = """
CREATE VIEW v_render_cost_with_project_weather AS
WITH project_weather AS (
    SELECT
        project_id,
        COUNT(*) AS weather_sync_count,
        COALESCE(SUM(cost_usd), 0) AS project_weather_cost_usd
    FROM usage_cost_events
    WHERE cost_category = 'weather_sync'
    GROUP BY project_id
)
SELECT
    r.id AS cost_event_id,
    r.source_job_id AS render_job_id,
    r.project_id,
    r.occurred_at,
    r.backend_or_provider,
    r.terminal_status,
    r.is_cache_hit,
    r.credits_charged,
    r.duration_ms,
    r.cost_usd AS render_cost_usd,
    COALESCE(w.weather_sync_count, 0) AS project_weather_sync_count,
    COALESCE(w.project_weather_cost_usd, 0) AS project_weather_cost_usd,
    r.cost_usd + COALESCE(w.project_weather_cost_usd, 0) AS render_plus_project_weather_usd,
    r.usage_json,
    r.rate_card_json
FROM usage_cost_events r
LEFT JOIN project_weather w ON w.project_id = r.project_id
WHERE r.cost_category = 'render_compute'
"""


def upgrade() -> None:
    op.add_column(
        "weather_sync_jobs",
        sa.Column("days_fetched", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "weather_sync_jobs",
        sa.Column("cache_hits", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_table(
        "usage_cost_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("cost_category", sa.String(length=24), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("source_job_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("backend_or_provider", sa.String(length=48), nullable=False),
        sa.Column("terminal_status", sa.String(length=24), nullable=False),
        sa.Column("is_cache_hit", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("credits_charged", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "cost_usd",
            sa.Numeric(precision=12, scale=6),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("usage_json", _JSON_VARIANT, server_default=sa.text("'{}'"), nullable=False),
        sa.Column("rate_card_json", _JSON_VARIANT, server_default=sa.text("'{}'"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_usage_cost_events_idempotency_key"),
        sa.CheckConstraint(
            "cost_category IN ('render_compute', 'weather_sync')",
            name="ck_usage_cost_events_category",
        ),
        sa.CheckConstraint(
            "terminal_status IN ('succeeded', 'failed', 'cancelled')",
            name="ck_usage_cost_events_status",
        ),
        sa.CheckConstraint("cost_usd >= 0", name="ck_usage_cost_events_cost_nonneg"),
    )
    op.create_index("ix_usage_cost_events_occurred_at", "usage_cost_events", ["occurred_at"])
    op.create_index("ix_usage_cost_events_project_id", "usage_cost_events", ["project_id"])
    op.create_index("ix_usage_cost_events_source_job_id", "usage_cost_events", ["source_job_id"])
    op.create_index(
        "ix_usage_cost_events_project_category_time",
        "usage_cost_events",
        ["project_id", "cost_category", "occurred_at"],
    )
    op.create_index(
        "ix_usage_cost_events_category_time",
        "usage_cost_events",
        ["cost_category", "occurred_at"],
    )
    op.execute(_PROJECT_COST_SUMMARY_VIEW)
    op.execute(_RENDER_WITH_WEATHER_VIEW)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_render_cost_with_project_weather")
    op.execute("DROP VIEW IF EXISTS v_project_cost_summary")
    op.drop_index("ix_usage_cost_events_category_time", table_name="usage_cost_events")
    op.drop_index("ix_usage_cost_events_project_category_time", table_name="usage_cost_events")
    op.drop_index("ix_usage_cost_events_source_job_id", table_name="usage_cost_events")
    op.drop_index("ix_usage_cost_events_project_id", table_name="usage_cost_events")
    op.drop_index("ix_usage_cost_events_occurred_at", table_name="usage_cost_events")
    op.drop_table("usage_cost_events")
    op.drop_column("weather_sync_jobs", "cache_hits")
    op.drop_column("weather_sync_jobs", "days_fetched")
