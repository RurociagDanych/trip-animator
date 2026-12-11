from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from sqlalchemy import delete, select
from test_gold_per_user_build import _runtime
from test_gold_plan import NOW, _Env
from trip_airflow.gold import build_state, user_build
from trip_airflow.gold.user_build import build_user_gold
from trip_api.db import Project, Stage


@pytest.fixture
def env(airflow_harness: AirflowTaskHarness, tmp_path: Path) -> _Env:
    return _Env(airflow_harness, tmp_path)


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
