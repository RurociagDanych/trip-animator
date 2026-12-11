"""Pure-Python Airflow task functions for Trip Animator orchestration."""

from trip_airflow.dbt_gold import (
    discover_silver_parquets,
    materialize_gold_marts,
    publish_gold_duckdb,
    validate_gold_marts,
)
from trip_airflow.gold.cleanup import remove_legacy_shared_gold, remove_orphan_user_dirs
from trip_airflow.gold.refs import list_users_with_silver
from trip_airflow.gold.user_build import build_user_gold
from trip_airflow.maintenance_audit import (
    ORPHAN_SILVER_MIN_AGE_HOURS,
    ReconciliationError,
    SilverAuditError,
    reconcile_postgres_and_object_store,
    run_retention_reap,
    validate_silver_parquet_metadata,
)
from trip_airflow.runtime import AirflowRuntime, open_runtime, resolve_gold_output_dir
from trip_airflow.storage_helpers import (
    list_object_keys,
    list_objects_with_mtime,
    object_exists,
)
from trip_airflow.strava_sync import (
    StravaUpstreamError,
    discover_active_strava_connections,
    summarize_strava_sync,
    sync_strava_connection,
)

__all__ = [
    "ORPHAN_SILVER_MIN_AGE_HOURS",
    "AirflowRuntime",
    "ReconciliationError",
    "SilverAuditError",
    "StravaUpstreamError",
    "build_user_gold",
    "discover_active_strava_connections",
    "discover_silver_parquets",
    "list_object_keys",
    "list_objects_with_mtime",
    "list_users_with_silver",
    "materialize_gold_marts",
    "object_exists",
    "open_runtime",
    "publish_gold_duckdb",
    "reconcile_postgres_and_object_store",
    "remove_legacy_shared_gold",
    "remove_orphan_user_dirs",
    "resolve_gold_output_dir",
    "run_retention_reap",
    "summarize_strava_sync",
    "sync_strava_connection",
    "validate_gold_marts",
    "validate_silver_parquet_metadata",
]
