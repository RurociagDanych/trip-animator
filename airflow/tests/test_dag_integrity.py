from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from airflow.task.priority_strategy import _AbsolutePriorityWeightStrategy

pytest.importorskip("airflow")


def _load_dagbag(tmp_path: Path, monkeypatch: Any) -> Any:
    airflow_home = tmp_path / "airflow_home"
    airflow_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AIRFLOW_HOME", str(airflow_home))
    monkeypatch.setenv("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", f"sqlite:///{tmp_path}/airflow.db")
    monkeypatch.setenv("AIRFLOW__CORE__LOAD_EXAMPLES", "False")

    try:
        from airflow.dag_processing.dagbag import DagBag  # type: ignore[import-not-found]
    except ImportError:
        from airflow.models import DagBag

    repo_root = Path(__file__).resolve().parents[2]
    dag_folder = repo_root / "airflow" / "dags"
    return DagBag(dag_folder=str(dag_folder), include_examples=False)


def test_all_three_dags_load_without_errors_or_cycles(tmp_path: Path, monkeypatch: Any) -> None:
    dagbag = _load_dagbag(tmp_path, monkeypatch)
    assert dagbag.import_errors == {}

    expected_ids = {
        "trip_dbt_gold_pipeline",
        "trip_strava_incremental_sync",
        "trip_platform_maintenance_and_audit",
    }
    assert expected_ids <= set(dagbag.dags.keys())

    for dag_id in expected_ids:
        dag = dagbag.dags[dag_id]
        assert dag.catchup is False
        assert dag.max_active_runs == (2 if dag_id == "trip_dbt_gold_pipeline" else 1)
        assert "trip-animator" in dag.tags
        # Topological sort raises AirflowDagCycleException if any cycle exists
        sorted_tasks = dag.topological_sort()
        assert len(sorted_tasks) == len(dag.tasks)


def test_dag_schedules_tasks_edges_and_zero_secret_literals(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from airflow.serialization.enums import Encoding
    from airflow.serialization.serialized_objects import SerializedDAG

    dagbag = _load_dagbag(tmp_path, monkeypatch)

    gold_dag = dagbag.dags["trip_dbt_gold_pipeline"]
    assert str(gold_dag.schedule) == "* * * * *"
    assert gold_dag.is_paused_upon_creation is False
    assert gold_dag.max_active_runs == 2
    assert set(gold_dag.tags) == {"trip-animator", "medallion", "dbt", "gold"}
    assert set(gold_dag.task_ids) == {"plan_gold_builds", "build_gold_for_user"}
    plan_task = gold_dag.get_task("plan_gold_builds")
    assert plan_task.downstream_task_ids == {"build_gold_for_user"}
    assert plan_task.execution_timeout == timedelta(minutes=2)
    assert plan_task.retries == 0
    build_task = gold_dag.get_task("build_gold_for_user")
    assert build_task.downstream_task_ids == set()
    assert build_task.max_active_tis_per_dag == 2
    assert build_task.max_active_tis_per_dagrun is None
    assert build_task.execution_timeout == timedelta(minutes=45)
    assert build_task.retries == 0
    assert build_task.is_mapped

    strava_dag = dagbag.dags["trip_strava_incremental_sync"]
    assert str(strava_dag.schedule) == "* * * * *"
    assert strava_dag.is_paused_upon_creation is False
    assert strava_dag.get_task("schedule_and_process_vault_syncs").priority_weight == 10
    assert isinstance(
        strava_dag.get_task("schedule_and_process_vault_syncs").weight_rule,
        _AbsolutePriorityWeightStrategy,
    )
    assert set(strava_dag.tags) == {"trip-animator", "strava", "vault"}
    assert set(strava_dag.task_ids) == {"schedule_and_process_vault_syncs"}
    serialized = SerializedDAG.to_dict(strava_dag)
    assert serialized["dag"]["dag_id"] == "trip_strava_incremental_sync"
    serialized_task = serialized["dag"]["tasks"][0][Encoding.VAR]
    assert serialized_task["task_id"] == "schedule_and_process_vault_syncs"
    assert serialized_task["task_type"] == "_PythonDecoratedOperator"

    maint_dag = dagbag.dags["trip_platform_maintenance_and_audit"]
    assert str(maint_dag.schedule) == "0 3 * * *"
    assert set(maint_dag.tags) == {"trip-animator", "maintenance", "reaper", "audit"}
    assert set(maint_dag.task_ids) == {
        "run_retention_reap",
        "reconcile_postgres_and_object_store",
        "validate_silver_parquet_metadata",
    }
    assert maint_dag.get_task("run_retention_reap").downstream_task_ids == {
        "reconcile_postgres_and_object_store"
    }
    assert maint_dag.get_task("reconcile_postgres_and_object_store").downstream_task_ids == {
        "validate_silver_parquet_metadata"
    }
    from trip_airflow.maintenance_audit import ORPHAN_SILVER_MIN_AGE_HOURS, ORPHAN_SWEEP_MAX_OBJECTS

    assert maint_dag.params["dry_run"] is False
    assert maint_dag.params["delete_orphans"] is False
    assert maint_dag.params["delete_silver_orphans"] is True
    assert maint_dag.params["orphan_min_age_hours"] == ORPHAN_SILVER_MIN_AGE_HOURS
    assert maint_dag.get_task("validate_silver_parquet_metadata").trigger_rule == "all_done"
    assert maint_dag.params["orphan_sweep_max_objects"] == ORPHAN_SWEEP_MAX_OBJECTS
    assert maint_dag.params["fail_on_missing"] is True
    assert maint_dag.params["fail_on_corrupt"] is True

    # Ensure DAG source files and serialized params contain no hardcoded secret literals
    repo_root = Path(__file__).resolve().parents[2]
    forbidden_markers = (
        "dev-postgres-password",
        "minioadmin-change-me",
        "Bearer ",
        "dev-only-session-secret",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    )
    for dag_file in (repo_root / "airflow" / "dags").glob("*.py"):
        content = dag_file.read_text(encoding="utf-8")
        for marker in forbidden_markers:
            assert marker not in content

    params_blob = json.dumps({k: maint_dag.params[k] for k in maint_dag.params})
    for marker in forbidden_markers:
        assert marker not in params_blob


def test_reconcile_task_reports_why_deletion_was_skipped(tmp_path: Path, monkeypatch: Any) -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    dagbag = _load_dagbag(tmp_path, monkeypatch)
    task = dagbag.dags["trip_platform_maintenance_and_audit"].get_task(
        "reconcile_postgres_and_object_store"
    )
    callable_globals = task.python_callable.__globals__
    counts = {
        key: 0
        for key in (
            "stages_checked",
            "render_jobs_checked",
            "missing_bronze_count",
            "missing_silver_count",
            "missing_render_count",
            "orphaned_bronze_count",
            "orphaned_silver_count",
            "orphaned_lod_count",
            "orphaned_outputs_count",
            "deleted_orphans_count",
            "skipped_recent_orphans_count",
        )
    }
    full = {**counts, "dry_run": False, "deletion_skipped_reason": "2 referenced object(s) missing"}

    @contextmanager
    def fake_runtime() -> Any:
        @contextmanager
        def session() -> Any:
            yield object()

        yield SimpleNamespace(store=object(), session_factory=session)

    monkeypatch.setitem(callable_globals, "open_runtime", fake_runtime)
    monkeypatch.setitem(
        callable_globals, "reconcile_postgres_and_object_store_fn", lambda *a, **k: full
    )

    result = task.python_callable(params={})

    assert result["deletion_skipped_reason"] == "2 referenced object(s) missing"


def test_marked_trails_build_dag_is_manual_single_run_with_its_own_pool(
    tmp_path: Path, monkeypatch: Any
) -> None:
    dagbag = _load_dagbag(tmp_path, monkeypatch)
    assert dagbag.import_errors == {}

    dag = dagbag.dags["trip_marked_trails_build"]
    assert dag.schedule is None
    assert dag.catchup is False
    assert dag.max_active_runs == 1
    assert {"trip-animator", "marked-trails"} <= set(dag.tags)
    assert dag.params["region"] == "europe"
    assert set(dag.task_ids) == {"build_and_publish"}
    task = dag.get_task("build_and_publish")
    assert task.pool == "marked_trails_build"
    assert task.retries == 0


def test_marked_trails_build_dag_rejects_a_malformed_region(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from airflow.exceptions import ParamValidationError

    dag = _load_dagbag(tmp_path, monkeypatch).dags["trip_marked_trails_build"]

    dag.params.update({"region": "europe/andorra"})
    with pytest.raises(ParamValidationError):
        dag.params.update({"region": "Europe;bad"})


def test_pool_is_created_idempotently_in_airflow_init() -> None:
    compose = (Path(__file__).resolve().parents[2] / "infra" / "compose.yaml").read_text(
        encoding="utf-8"
    )

    assert "airflow pools set marked_trails_build 1" in compose


def test_silver_replay_task_is_bounded_by_the_replay_execution_timeout(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from trip_api.ingest import SILVER_REPLAY_EXECUTION_TIMEOUT

    dagbag = _load_dagbag(tmp_path, monkeypatch)

    task = dagbag.dags["trip_silver_backfill"].get_task("replay_silver_stages")

    assert task.execution_timeout == SILVER_REPLAY_EXECUTION_TIMEOUT


def test_minute_sync_task_cannot_outlive_the_next_runs(tmp_path: Path, monkeypatch: Any) -> None:
    dagbag = _load_dagbag(tmp_path, monkeypatch)

    task = dagbag.dags["trip_strava_incremental_sync"].get_task("schedule_and_process_vault_syncs")

    assert task.execution_timeout == timedelta(minutes=5)
