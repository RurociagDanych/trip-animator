"""Gold DuckDB schema version lookups and mart validation."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import duckdb
from trip_telemetry.duckdb_queries import resolve_dbt_project_dir

from trip_airflow.gold.layout import user_gold_db_path
from trip_airflow.runtime import resolve_gold_output_dir

_PARITY_TOLERANCE = 1e-6
_SCHEMA_VERSION_VAR = re.compile(r"^\s+gold_schema_version:\s*(\d+)\s*$", re.MULTILINE)


def _dbt_gold_schema_version(dbt_project_dir: Path | None) -> int:
    """Return the `gold_schema_version` var of the dbt project the build runs."""
    project_file = resolve_dbt_project_dir(dbt_project_dir) / "dbt_project.yml"
    match = _SCHEMA_VERSION_VAR.search(project_file.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"{project_file} does not define the gold_schema_version var")
    return int(match.group(1))


def _gold_schema_version(db_path: Path) -> int | None:
    """Return the version in `gold_schema_info`, or None when the table or its row is missing."""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        row = con.execute("SELECT MAX(schema_version) FROM gold_schema_info").fetchone()
    except duckdb.CatalogException:
        return None
    finally:
        con.close()
    return int(row[0]) if row is not None and row[0] is not None else None


def validate_gold_marts(
    *,
    user_id: uuid.UUID,
    gold_dir: Path | str | None = None,
    expected_stage_count: int | None = None,
) -> dict[str, Any]:
    """Validate one user's Gold DuckDB marts for existence, completeness, non-negativity, parity."""
    duckdb_path = user_gold_db_path(resolve_gold_output_dir(gold_dir), user_id)
    return _validate_gold_db(duckdb_path, expected_stage_count=expected_stage_count)


def _validate_gold_db(
    duckdb_path: Path,
    *,
    expected_stage_count: int | None,
    dbt_project_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate the Gold DuckDB file at `duckdb_path`; shared by candidates and the live DB."""
    if not duckdb_path.is_file():
        raise FileNotFoundError(f"Gold DuckDB database not found at {duckdb_path}")

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        table_rows = con.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'main'
            """
        ).fetchall()
        tables = {str(r[0]) for r in table_rows}
        required_tables = {
            "mart_stage_summary",
            "mart_trip_daily_summary",
            "fct_climbs",
            "fct_splits",
            "fct_dwell_stops",
            "mart_stage_geo_context",
            "mart_user_career_summary",
            "mart_spatial_coverage_h3",
            "gold_schema_info",
        }
        missing_tables = sorted(required_tables - tables)
        if missing_tables:
            raise ValueError(f"Gold DuckDB missing required mart tables: {missing_tables}")

        expected_version = _dbt_gold_schema_version(dbt_project_dir)
        version_row = con.execute("SELECT MAX(schema_version) FROM gold_schema_info").fetchone()
        found_version = (
            int(version_row[0]) if version_row is not None and version_row[0] is not None else None
        )
        if found_version != expected_version:
            raise ValueError(
                f"Gold DuckDB schema version {found_version} does not match the dbt project "
                f"version {expected_version}"
            )

        stage_agg = con.execute(
            """
            SELECT
                COUNT(*)::BIGINT AS stage_rows,
                COALESCE(SUM(point_count), 0)::BIGINT AS total_points,
                COALESCE(SUM(total_distance_m), 0.0)::DOUBLE AS total_distance_m,
                COALESCE(SUM(elevation_gain_m), 0.0)::DOUBLE AS total_elevation_gain_m,
                COALESCE(SUM(elevation_loss_m), 0.0)::DOUBLE AS total_elevation_loss_m,
                COALESCE(SUM(moving_seconds), 0.0)::DOUBLE AS total_moving_seconds,
                COALESCE(SUM(elapsed_seconds), 0.0)::DOUBLE AS total_elapsed_seconds,
                SUM(
                    CASE
                        WHEN point_count IS NULL
                          OR point_count <= 0
                          OR total_distance_m < 0
                          OR elevation_gain_m < 0
                          OR elevation_loss_m < 0
                          OR moving_seconds < 0
                          OR elapsed_seconds < 0
                        THEN 1
                        ELSE 0
                    END
                )::BIGINT AS invalid_rows
            FROM mart_stage_summary
            """
        ).fetchone()
        assert stage_agg is not None

        daily_agg = con.execute(
            """
            SELECT
                COUNT(*)::BIGINT AS daily_rows,
                COALESCE(SUM(stage_count), 0)::BIGINT AS sum_stage_count,
                COALESCE(SUM(total_points), 0)::BIGINT AS sum_total_points,
                COALESCE(SUM(total_distance_m), 0.0)::DOUBLE AS sum_distance_m,
                COALESCE(SUM(total_elevation_gain_m), 0.0)::DOUBLE AS sum_elevation_gain_m,
                COALESCE(SUM(total_elevation_loss_m), 0.0)::DOUBLE AS sum_elevation_loss_m,
                COALESCE(SUM(total_moving_seconds), 0.0)::DOUBLE AS sum_moving_seconds,
                COALESCE(SUM(total_elapsed_seconds), 0.0)::DOUBLE AS sum_elapsed_seconds
            FROM mart_trip_daily_summary
            """
        ).fetchone()
        assert daily_agg is not None
    finally:
        con.close()

    stage_rows = int(stage_agg[0])
    stage_points = int(stage_agg[1])
    stage_dist = float(stage_agg[2])
    stage_gain = float(stage_agg[3])
    stage_loss = float(stage_agg[4])
    stage_moving = float(stage_agg[5])
    stage_elapsed = float(stage_agg[6])
    invalid_rows = int(stage_agg[7] or 0)

    daily_rows = int(daily_agg[0])
    daily_stage_count = int(daily_agg[1])
    daily_points = int(daily_agg[2])
    daily_dist = float(daily_agg[3])
    daily_gain = float(daily_agg[4])
    daily_loss = float(daily_agg[5])
    daily_moving = float(daily_agg[6])
    daily_elapsed = float(daily_agg[7])

    if stage_rows <= 0:
        raise ValueError("mart_stage_summary is empty")
    if expected_stage_count is not None and stage_rows != expected_stage_count:
        raise ValueError(
            f"mart_stage_summary row count ({stage_rows}) != discovered stages "
            f"({expected_stage_count})"
        )
    if invalid_rows > 0:
        raise ValueError(f"mart_stage_summary contains {invalid_rows} invalid/negative row(s)")

    if stage_rows != daily_stage_count:
        raise ValueError(
            f"Stage count parity mismatch: stage={stage_rows} vs daily={daily_stage_count}"
        )
    if stage_points != daily_points:
        raise ValueError(
            f"Point count parity mismatch: stage={stage_points} vs daily={daily_points}"
        )

    float_checks = [
        ("total_distance_m", stage_dist, daily_dist),
        ("elevation_gain_m", stage_gain, daily_gain),
        ("elevation_loss_m", stage_loss, daily_loss),
        ("moving_seconds", stage_moving, daily_moving),
        ("elapsed_seconds", stage_elapsed, daily_elapsed),
    ]
    for metric_name, stage_val, daily_val in float_checks:
        if abs(stage_val - daily_val) > _PARITY_TOLERANCE:
            raise ValueError(f"Mart parity mismatch for {metric_name}: {stage_val} vs {daily_val}")

    return {
        "validated": True,
        "stage_count": stage_rows,
        "daily_row_count": daily_rows,
        "total_points": stage_points,
        "total_distance_m": round(stage_dist, 2),
        "total_elevation_gain_m": round(stage_gain, 2),
    }
