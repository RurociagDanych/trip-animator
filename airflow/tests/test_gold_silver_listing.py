from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from test_airflow_tasks import _write_minimal_marts
from test_gold_per_user_build import _MemoryS3Store, _runtime, _two_users
from trip_airflow.gold.refs import _list_active_stage_silver_refs
from trip_airflow.gold.user_build import build_user_gold


def _project_prefixes(h: AirflowTaskHarness, user_id: uuid.UUID) -> list[str]:
    with h.session_factory() as db:
        refs = _list_active_stage_silver_refs(db, user_id)
    return sorted({ref.key.rsplit("/", 1)[0] + "/" for ref in refs})


def test_a_user_build_lists_only_the_silver_prefixes_of_that_users_projects(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    listed: list[str] = []
    inner_iter = store.iter_objects

    def _recording(prefix: str = "") -> Any:
        listed.append(prefix)
        return inner_iter(prefix)

    monkeypatch.setattr(store, "iter_objects", _recording)

    def _fake(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        files = sorted(Path(silver_glob).parent.parent.rglob("*.parquet"))
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=len(files))
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake)

    build_user_gold(_runtime(airflow_harness, store), bob.id, gold_dir=airflow_harness.gold_dir)

    bob_prefixes = _project_prefixes(airflow_harness, bob.id)
    assert len(bob_prefixes) == 2
    assert sorted(p for p in listed if p.startswith("silver/")) == bob_prefixes
    assert not set(_project_prefixes(airflow_harness, alice.id)) & set(listed)
