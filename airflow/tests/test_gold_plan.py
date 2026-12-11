from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from sqlalchemy import delete, event, update
from test_airflow_tasks import _write_minimal_marts
from test_gold_input_fingerprint import _dbt_dir
from test_gold_per_user_build import _runtime
from trip_airflow.gold import build_state, plan, user_build
from trip_airflow.gold.input_fingerprint import all_gold_input_fingerprints
from trip_airflow.gold.layout import user_gold_db_path
from trip_airflow.gold.plan import (
    GOLD_MAX_USERS_PER_RUN,
    GOLD_STALE_AFTER,
    GOLD_STALE_BUILDS_PER_RUN,
    plan_gold_builds,
)
from trip_airflow.gold.user_build import build_user_gold
from trip_api.db import Stage
from trip_api.gold_build_state import GoldBuildState
from trip_object_store import LEGACY_SHARED_GOLD_KEY

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


class _Env:
    def __init__(self, h: AirflowTaskHarness, tmp_path: Path) -> None:
        self.h = h
        self.dbt_dir = _dbt_dir(tmp_path, 1)
        self.count = 0

    def user(self) -> uuid.UUID:
        self.count += 1
        user = self.h.create_user(f"plan{self.count}@example.com")
        self.h.ingest_sample_stage(self.h.create_project(user.id))
        return user.id

    def fingerprint(self, user_id: uuid.UUID) -> str:
        with self.h.session_factory() as db:
            return all_gold_input_fingerprints(db, self.dbt_dir)[user_id]

    def state(self, user_id: uuid.UUID, **values: Any) -> None:
        with self.h.session_factory() as db:
            db.add(GoldBuildState(user_id=user_id, **values))
            db.commit()

    def built(self, user_id: uuid.UUID, **values: Any) -> None:
        values.setdefault("built_at", NOW - timedelta(minutes=5))
        self.state(user_id, built_input_fingerprint=self.fingerprint(user_id), **values)

    def plan(self, now: datetime = NOW) -> list[uuid.UUID]:
        with self.h.session_factory() as db:
            return plan_gold_builds(
                db,
                self.h.store,
                now=now,
                gold_dir=self.h.gold_dir,
                dbt_project_dir=self.dbt_dir,
            )


@pytest.fixture
def env(airflow_harness: AirflowTaskHarness, tmp_path: Path) -> _Env:
    return _Env(airflow_harness, tmp_path)


def test_a_user_without_state_is_planned(env: _Env) -> None:
    alice = env.user()
    assert env.plan() == [alice]


def test_unchanged_users_produce_an_empty_plan(env: _Env) -> None:
    env.built(env.user())
    env.built(env.user())
    assert env.plan() == []


def test_a_changed_fingerprint_plans_only_that_user(env: _Env) -> None:
    alice, bob = env.user(), env.user()
    env.built(alice)
    env.state(bob, built_input_fingerprint="g1:1:stale", built_at=NOW)
    assert env.plan() == [bob]


def test_a_state_row_without_a_fingerprint_is_planned(env: _Env) -> None:
    alice = env.user()
    env.state(alice, built_input_fingerprint=None)
    assert env.plan() == [alice]


def test_users_older_than_a_day_are_stale_and_capped_at_two(env: _Env) -> None:
    users = [env.user() for _ in range(3)]
    for offset, user in enumerate(users):
        env.built(user, built_at=NOW - GOLD_STALE_AFTER - timedelta(hours=3 - offset))
    planned = env.plan()
    assert GOLD_STALE_BUILDS_PER_RUN == 2
    assert planned == users[:2]


def test_a_build_just_inside_a_day_is_not_stale(env: _Env) -> None:
    env.built(env.user(), built_at=NOW - GOLD_STALE_AFTER + timedelta(seconds=1))
    assert env.plan() == []


def test_users_in_backoff_are_excluded_until_it_expires(env: _Env) -> None:
    alice = env.user()
    env.state(
        alice,
        built_input_fingerprint=None,
        consecutive_failures=2,
        next_attempt_at=NOW + timedelta(minutes=3),
    )
    assert env.plan() == []
    assert env.plan(NOW + timedelta(minutes=3, seconds=1)) == [alice]


def test_a_change_during_backoff_does_not_bypass_it(env: _Env) -> None:
    alice = env.user()
    env.state(
        alice,
        built_input_fingerprint="g1:1:old",
        consecutive_failures=1,
        next_attempt_at=NOW + timedelta(minutes=30),
    )
    assert env.plan() == []


def test_the_plan_is_capped_at_four_with_changed_users_first(env: _Env) -> None:
    stale = [env.user() for _ in range(2)]
    for offset, user in enumerate(stale):
        env.built(user, built_at=NOW - GOLD_STALE_AFTER - timedelta(hours=1 + offset))
    changed = [env.user() for _ in range(3)]
    for user in changed:
        env.state(user, built_input_fingerprint="g1:1:old", built_at=NOW)
    planned = env.plan()
    assert GOLD_MAX_USERS_PER_RUN == 4
    assert len(planned) == 4
    assert set(planned[:3]) == set(changed)
    assert planned[3] == stale[1]


def test_changed_users_are_ordered_by_the_oldest_attempt_first(env: _Env) -> None:
    never, early, late = env.user(), env.user(), env.user()
    env.state(late, built_input_fingerprint="x", last_attempt_at=NOW - timedelta(minutes=1))
    env.state(early, built_input_fingerprint="x", last_attempt_at=NOW - timedelta(hours=1))
    assert env.plan() == [never, early, late]


def test_a_user_with_state_but_no_silver_is_planned_for_cleanup(env: _Env) -> None:
    alice, bob = env.user(), env.user()
    env.built(alice)
    env.built(bob)
    with env.h.session_factory() as db:
        db.execute(delete(Stage))
        db.commit()
    assert set(env.plan()) == {alice, bob}


def test_a_user_without_silver_and_without_state_is_not_planned(env: _Env) -> None:
    env.h.create_user("quiet@example.com")
    assert env.plan() == []


def test_a_killed_build_is_excluded_until_its_backoff_then_retried(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = env.user()
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)

    def _killed(*_: Any, **__: Any) -> dict[str, Any]:
        raise KeyboardInterrupt

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _killed)
    with pytest.raises(KeyboardInterrupt):
        build_user_gold(
            _runtime(env.h), alice, gold_dir=env.h.gold_dir, dbt_project_dir=env.dbt_dir
        )
    lease_end = NOW + build_state.GOLD_BUILD_TIMEOUT + timedelta(minutes=2)
    assert env.plan(NOW + timedelta(minutes=2, seconds=1)) == []
    assert env.plan(lease_end - timedelta(seconds=1)) == []
    assert env.plan(lease_end + timedelta(seconds=1)) == [alice]


def test_a_build_in_flight_holds_its_lease_while_a_later_run_plans_other_users(env: _Env) -> None:
    running = env.user()
    other = env.user()
    build_state.record_attempt_start(env.h.session_factory, running, NOW)
    later = NOW + build_state.GOLD_BUILD_TIMEOUT - timedelta(minutes=1)
    assert env.plan(later) == [other]


def test_a_burst_during_a_build_yields_exactly_one_follow_up(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = env.user()
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)

    def _fake(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        files = sorted(Path(silver_glob).parent.parent.rglob("*.parquet"))
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=len(files))
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake)
    real = user_build.materialize_gold_marts
    writes = {"done": False}

    def _write_then_build(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if not writes["done"]:
            writes["done"] = True
            project = env.h.create_project(alice, "burst")
            env.h.ingest_sample_stage(project, name="burst-1")
        return real(*args, **kwargs)

    monkeypatch.setattr(user_build, "materialize_gold_marts", _write_then_build)
    assert env.plan() == [alice]
    build_user_gold(_runtime(env.h), alice, gold_dir=env.h.gold_dir, dbt_project_dir=env.dbt_dir)
    assert env.plan(NOW + timedelta(minutes=1)) == [alice]
    build_user_gold(_runtime(env.h), alice, gold_dir=env.h.gold_dir, dbt_project_dir=env.dbt_dir)
    assert env.plan(NOW + timedelta(minutes=2)) == []


def test_the_legacy_shared_file_stays_until_every_user_has_been_built(env: _Env) -> None:
    alice, bob = env.user(), env.user()
    env.h.store.put_bytes(LEGACY_SHARED_GOLD_KEY, b"legacy")
    env.built(alice)
    env.state(bob, built_input_fingerprint=None, built_at=None)
    env.plan()
    assert env.h.store.exists(LEGACY_SHARED_GOLD_KEY)
    with env.h.session_factory() as db:
        state = db.get(GoldBuildState, bob)
        assert state is not None
        state.built_at = NOW
        db.commit()
    env.plan()
    assert not env.h.store.exists(LEGACY_SHARED_GOLD_KEY)


def test_the_legacy_shared_file_stays_while_a_user_has_no_state_row(env: _Env) -> None:
    alice, _ = env.user(), env.user()
    env.h.store.put_bytes(LEGACY_SHARED_GOLD_KEY, b"legacy")
    env.built(alice)
    env.plan()
    assert env.h.store.exists(LEGACY_SHARED_GOLD_KEY)


def test_orphan_user_directories_are_swept_every_run(env: _Env) -> None:
    alice = env.user()
    env.built(alice)
    orphan = uuid.uuid4()
    orphan_db = user_gold_db_path(env.h.gold_dir, orphan)
    orphan_db.parent.mkdir(parents=True)
    orphan_db.write_bytes(b"x")
    env.plan()
    assert not orphan_db.parent.exists()


def test_a_failing_housekeeping_step_never_blocks_planning(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = env.user()

    def _boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("store unreachable")

    monkeypatch.setattr(plan, "remove_orphan_user_dirs", _boom)
    monkeypatch.setattr(plan, "remove_legacy_shared_gold", _boom)
    assert env.plan() == [alice]


def test_a_real_silver_change_goes_before_a_schema_bump_wave(env: _Env, tmp_path: Path) -> None:
    new_dir = _dbt_dir(tmp_path, 2)
    wave = [env.user() for _ in range(5)]
    for index, user in enumerate(wave):
        env.built(
            user,
            last_attempt_at=NOW - timedelta(hours=2, minutes=index),
            built_at=NOW - timedelta(hours=2, minutes=index),
        )
    changer = env.user()
    with env.h.session_factory() as db:
        built_fp = all_gold_input_fingerprints(db, new_dir)[changer]
    env.state(
        changer,
        built_input_fingerprint=built_fp,
        built_at=NOW - timedelta(minutes=1),
        last_attempt_at=NOW - timedelta(minutes=1),
    )
    env.h.ingest_sample_stage(env.h.create_project(changer))

    with env.h.session_factory() as db:
        planned = plan_gold_builds(
            db, env.h.store, now=NOW, gold_dir=env.h.gold_dir, dbt_project_dir=new_dir
        )

    assert planned[0] == changer
    assert len(planned) == 4
    assert set(planned[1:]) <= set(wave)


def test_the_legacy_shared_file_stays_when_no_user_has_stage_silver(env: _Env) -> None:
    env.h.store.put_bytes(LEGACY_SHARED_GOLD_KEY, b"legacy")
    assert env.plan() == []
    assert env.h.store.exists(LEGACY_SHARED_GOLD_KEY)


def test_a_whitespace_only_silver_key_is_cleaned_up_once_not_every_minute(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_state, "utcnow", lambda: NOW)
    alice = env.user()
    with env.h.session_factory() as db:
        db.execute(update(Stage).values(silver_object_key="   "))
        db.commit()
    assert env.plan() == [alice]

    result = build_user_gold(
        _runtime(env.h), alice, gold_dir=env.h.gold_dir, dbt_project_dir=env.dbt_dir
    )

    assert result["reason"] == "no_silver"
    assert env.plan(NOW + timedelta(minutes=1)) == []
    assert env.plan(NOW + timedelta(minutes=2)) == []


def test_the_planner_reads_the_state_table_with_a_single_query(env: _Env) -> None:
    for _ in range(10):
        env.built(env.user())
    statements: list[str] = []

    def _record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(env.h.engine, "before_cursor_execute", _record)
    try:
        assert env.plan() == []
    finally:
        event.remove(env.h.engine, "before_cursor_execute", _record)

    assert len([s for s in statements if "gold_build_state" in s]) == 1
