"""Hourly Silver GeoParquet -> dbt-duckdb Gold pipeline DAG with one Gold DuckDB per user."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.sdk import dag, task
from trip_airflow.gold.cleanup import remove_legacy_shared_gold, remove_orphan_user_dirs
from trip_airflow.gold.refs import list_users_with_silver
from trip_airflow.gold.user_build import build_user_gold
from trip_airflow.runtime import open_runtime

# Each dbt-duckdb build needs up to about 1-2 GB and the VPS has 8 GB, so two builds run at once.
# A task-level cap works without creating an Airflow pool by hand.
GOLD_BUILD_PARALLELISM = 2


@dag(
    dag_id="trip_dbt_gold_pipeline",
    description="Build, validate and publish one dbt-duckdb Gold database per user.",
    schedule="0 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    tags=["trip-animator", "medallion", "dbt", "gold"],
    default_args={
        "owner": "trip-animator",
        "retries": 1,
        "retry_delay": timedelta(minutes=2),
    },
)
def trip_dbt_gold_pipeline() -> None:
    @task
    def sweep_orphan_gold_dirs() -> list[str]:
        with open_runtime() as rt:
            with rt.session_factory() as db:
                return remove_orphan_user_dirs(db)

    @task
    def list_gold_users() -> list[str]:
        with open_runtime() as rt:
            with rt.session_factory() as db:
                return [str(user_id) for user_id in list_users_with_silver(db)]

    @task(max_active_tis_per_dagrun=GOLD_BUILD_PARALLELISM)
    def build_gold_for_user(user_id: str) -> dict[str, Any]:
        with open_runtime() as rt:
            return build_user_gold(rt, uuid.UUID(user_id))

    @task(trigger_rule="all_success")
    def remove_legacy_shared_gold_files() -> dict[str, Any]:
        with open_runtime() as rt:
            return remove_legacy_shared_gold(rt.store)

    swept = sweep_orphan_gold_dirs()
    users = list_gold_users()
    swept >> users
    built = build_gold_for_user.expand(user_id=users)
    built >> remove_legacy_shared_gold_files()


trip_dbt_gold_pipeline()
