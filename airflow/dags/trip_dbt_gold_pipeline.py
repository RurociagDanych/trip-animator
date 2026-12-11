"""Minutely planner and per-user builds of the Silver GeoParquet -> dbt-duckdb Gold databases."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.sdk import dag, task
from trip_airflow.gold.build_state import GOLD_BUILD_TIMEOUT
from trip_airflow.gold.plan import plan_gold_builds as select_users_to_build
from trip_airflow.gold.user_build import build_user_gold
from trip_airflow.runtime import open_runtime

# Each dbt-duckdb build needs up to about 1-2 GB and the VPS has 8 GB, so two builds run at once.
# The cap is per DAG, not per run, so two overlapping runs still build at most two users in total
# and a slow build in one run does not stop the next minute's run from planning other users.
# A task-level cap works without creating an Airflow pool by hand.
GOLD_BUILD_PARALLELISM = 2


@dag(
    dag_id="trip_dbt_gold_pipeline",
    description=(
        "Minute planner + per-user Gold builds for users whose Gold Input Fingerprint "
        "changed or is older than 24 h"
    ),
    schedule="* * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=2,
    is_paused_upon_creation=False,
    tags=["trip-animator", "medallion", "dbt", "gold"],
    # The next minute is the retry, and failure backoff lives in gold_build_state. An Airflow
    # retry would hold one of the two run slots for its delay.
    default_args={"owner": "trip-animator", "retries": 0},
)
def trip_dbt_gold_pipeline() -> None:
    @task(execution_timeout=timedelta(minutes=2))
    def plan_gold_builds() -> list[str]:
        with open_runtime() as rt:
            with rt.session_factory() as db:
                planned = select_users_to_build(db, rt.store, now=datetime.now(UTC))
        return [str(user_id) for user_id in planned]

    # Above the 1800 s full-refresh dbt timeout plus Silver staging and upload.
    @task(max_active_tis_per_dag=GOLD_BUILD_PARALLELISM, execution_timeout=GOLD_BUILD_TIMEOUT)
    def build_gold_for_user(user_id: str) -> dict[str, Any]:
        with open_runtime() as rt:
            return build_user_gold(rt, uuid.UUID(user_id))

    build_gold_for_user.expand(user_id=plan_gold_builds())


trip_dbt_gold_pipeline()
