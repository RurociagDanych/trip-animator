from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from sqlalchemy import delete, select
from test_airflow_tasks import _write_minimal_marts
from test_gold_per_user_build import _runtime
from test_gold_plan import NOW, _Env
from trip_airflow.gold import build_state, user_build
from trip_airflow.gold.user_build import build_user_gold
from trip_api.db import Project, Stage
from trip_api.gold_build_state import GoldBuildState
from trip_object_store import LEGACY_SHARED_GOLD_KEY


@pytest.fixture
def env(airflow_harness: AirflowTaskHarness, tmp_path: Path) -> _Env:
    return _Env(airflow_harness, tmp_path)


@pytest.fixture
def fake_dbt(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def _fake(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        calls.append(1)
        files = sorted(Path(silver_glob).parent.parent.rglob("*.parquet"))
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=len(files))
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake)
    return calls


def _build(env: _Env, user_id: Any) -> dict[str, Any]:
    return build_user_gold(
        _runtime(env.h), user_id, gold_dir=env.h.gold_dir, dbt_project_dir=env.dbt_dir
    )


def test_silver_arriving_during_the_no_silver_cleanup_is_planned_again(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)
    alice = env.user()
    env.built(alice)
    with env.h.session_factory() as db:
        project_ids = list(db.scalars(select(Project.id).where(Project.owner_user_id == alice)))
        db.execute(delete(Stage).where(Stage.project_id.in_(project_ids)))
        db.commit()
    assert env.plan() == [alice]

    real_delete = user_build.delete_user_gold

    def _delete_while_a_new_stage_lands(*args: Any, **kwargs: Any) -> None:
        real_delete(*args, **kwargs)
        env.h.ingest_sample_stage(env.h.create_project(alice, "new"), name="new")

    monkeypatch.setattr(user_build, "delete_user_gold", _delete_while_a_new_stage_lands)
    result = _build(env, alice)
    assert result["reason"] == "no_silver"
    assert env.plan(NOW + timedelta(minutes=1)) == [alice]


def test_an_overlapping_run_does_not_build_an_up_to_date_user_again(
    env: _Env, fake_dbt: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)
    alice = env.user()
    assert alice in env.plan(NOW)
    assert alice in env.plan(NOW + timedelta(minutes=1))
    first = _build(env, alice)
    second = _build(env, alice)
    assert first["status"] == "success"
    assert (second["status"], second["reason"]) == ("skipped", "up_to_date")
    assert len(fake_dbt) == 1


def test_a_build_older_than_a_day_is_not_skipped_as_up_to_date(
    env: _Env, fake_dbt: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = env.user()
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW - timedelta(hours=25))
    assert _build(env, alice)["status"] == "success"
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)
    assert _build(env, alice)["status"] == "success"
    assert len(fake_dbt) == 2


def test_a_queued_duplicate_task_respects_the_failure_backoff(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)
    alice = env.user()
    calls: list[int] = []

    def _boom(*_: Any, **__: Any) -> dict[str, Any]:
        calls.append(1)
        raise RuntimeError("dbt failed")

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _boom)
    assert alice in env.plan(NOW)
    assert alice in env.plan(NOW + timedelta(minutes=1))
    with pytest.raises(RuntimeError):
        _build(env, alice)
    second = _build(env, alice)
    assert (second["status"], second["reason"]) == ("skipped", "not_due")
    assert len(calls) == 1


def test_a_first_partial_build_opens_the_legacy_gate(
    env: _Env, fake_dbt: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)
    h = env.h
    alice = h.create_user("partial@example.com")
    project = h.create_project(alice.id)
    for name in ("a", "b", "c"):
        h.ingest_sample_stage(project, name=name)
    missing = h.ingest_sample_stage(project, name="missing")
    h.store.delete(missing.silver_object_key)
    h.store.put_bytes(LEGACY_SHARED_GOLD_KEY, b"legacy")
    assert _build(env, alice.id)["status"] == "success"
    with h.session_factory() as db:
        state = db.get(GoldBuildState, alice.id)
        assert state is not None and state.built_at is not None
    assert env.plan(NOW + timedelta(hours=1)) == [alice.id]
    assert not h.store.exists(LEGACY_SHARED_GOLD_KEY)
