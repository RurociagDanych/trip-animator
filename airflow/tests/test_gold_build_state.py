from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from test_airflow_tasks import _write_minimal_marts
from test_gold_per_user_build import _runtime, _two_users, _write_marker_db
from trip_airflow.gold import build_state, user_build
from trip_airflow.gold.input_fingerprint import user_gold_input_fingerprint
from trip_airflow.gold.layout import user_gold_db_path, user_gold_dir
from trip_airflow.gold.plan import plan_gold_builds
from trip_airflow.gold.user_build import build_user_gold
from trip_api.db import Project, Stage, User
from trip_api.gold_build_state import GoldBuildState

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _state(h: AirflowTaskHarness, user_id: uuid.UUID) -> GoldBuildState | None:
    with h.session_factory() as db:
        return db.get(GoldBuildState, user_id)


def _fingerprint(h: AirflowTaskHarness, user_id: uuid.UUID) -> str | None:
    with h.session_factory() as db:
        return user_gold_input_fingerprint(db, user_id)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    now = [T0]
    monkeypatch.setattr(build_state, "utcnow", lambda: now[0])
    return now


@pytest.fixture
def fake_dbt(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        files = sorted(Path(silver_glob).parent.parent.rglob("*.parquet"))
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=len(files))
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake)


def _failing_dbt(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    def _boom(*_: Any, **__: Any) -> dict[str, Any]:
        raise error

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _boom)


def test_backoff_doubles_from_two_minutes_up_to_sixty() -> None:
    minutes = [build_state.backoff_delay(n) // timedelta(minutes=1) for n in range(1, 9)]
    assert minutes == [2, 4, 8, 16, 32, 60, 60, 60]


def test_a_successful_build_stores_the_pre_build_fingerprint_and_resets_backoff(
    airflow_harness: AirflowTaskHarness, clock: list[datetime], fake_dbt: None
) -> None:
    alice, _ = _two_users(airflow_harness)
    with airflow_harness.session_factory() as db:
        db.add(
            GoldBuildState(
                user_id=alice.id,
                consecutive_failures=3,
                next_attempt_at=T0 - timedelta(minutes=1),
                last_error_class="RuntimeError",
            )
        )
        db.commit()
    expected = _fingerprint(airflow_harness, alice.id)

    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)

    assert result["status"] == "success"
    state = _state(airflow_harness, alice.id)
    assert state is not None
    assert state.built_input_fingerprint == expected
    assert _aware(state.built_at) == T0
    assert _aware(state.last_attempt_at) == T0
    assert state.consecutive_failures == 0
    assert state.next_attempt_at is None
    assert state.last_error_class is None


def test_failures_record_the_error_class_and_grow_the_backoff(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)
    _failing_dbt(monkeypatch, RuntimeError("secret detail that must not be stored"))
    seen: list[tuple[int, int]] = []
    for _ in range(7):
        with pytest.raises(RuntimeError):
            build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
        state = _state(airflow_harness, alice.id)
        assert state is not None
        assert state.last_error_class == "RuntimeError"
        assert state.built_input_fingerprint is None
        assert _aware(state.next_attempt_at) is not None
        wait = _aware(state.next_attempt_at) - clock[0]  # type: ignore[operator]
        seen.append((state.consecutive_failures, wait // timedelta(minutes=1)))
        clock[0] += timedelta(hours=2)
    assert seen == [(1, 2), (2, 4), (3, 8), (4, 16), (5, 32), (6, 60), (7, 60)]


def test_a_killed_build_leaves_the_pessimistic_attempt_record(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)
    _failing_dbt(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    state = _state(airflow_harness, alice.id)
    assert state is not None
    assert state.consecutive_failures == 1
    assert state.last_error_class == "Interrupted"
    assert _aware(state.next_attempt_at) == T0 + build_state.GOLD_BUILD_TIMEOUT + timedelta(
        minutes=2
    )
    assert state.built_input_fingerprint is None


def test_a_caught_failure_replaces_the_lease_with_the_backoff_from_the_failure_time(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)

    def _slow_failure(*_: Any, **__: Any) -> dict[str, Any]:
        clock[0] += timedelta(minutes=10)
        raise RuntimeError("boom")

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _slow_failure)
    with pytest.raises(RuntimeError):
        build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    state = _state(airflow_harness, alice.id)
    assert state is not None
    assert _aware(state.next_attempt_at) == T0 + timedelta(minutes=12)


def test_a_change_during_the_build_leaves_the_stored_fingerprint_behind(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    fake_dbt: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)
    before = _fingerprint(airflow_harness, alice.id)
    real = user_build.materialize_gold_marts

    def _materialize_after_a_write(*args: Any, **kwargs: Any) -> dict[str, Any]:
        with airflow_harness.session_factory() as db:
            project = db.query(Project).filter(Project.owner_user_id == alice.id).first()
            assert project is not None
        airflow_harness.ingest_sample_stage(project, name="late")
        return real(*args, **kwargs)

    monkeypatch.setattr(user_build, "materialize_gold_marts", _materialize_after_a_write)
    build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)

    state = _state(airflow_harness, alice.id)
    assert state is not None
    assert state.built_input_fingerprint == before
    assert _fingerprint(airflow_harness, alice.id) != before


def test_a_held_lock_skips_without_touching_the_state(
    airflow_harness: AirflowTaskHarness, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, _ = _two_users(airflow_harness)

    @contextmanager
    def _held(*_: Any) -> Iterator[bool]:
        yield False

    monkeypatch.setattr(user_build, "user_build_lock", _held)
    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert result["reason"] == "build_in_progress"
    assert _state(airflow_harness, alice.id) is None


def test_an_account_deleted_before_the_state_commit_removes_the_gold(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    fake_dbt: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)

    def _fk_violation(*_: Any, **__: Any) -> None:
        _delete_account(airflow_harness, alice.id)
        raise IntegrityError("insert", {}, Exception("fk"))

    monkeypatch.setattr(user_build.build_state, "record_build_success", _fk_violation)
    gold = airflow_harness.gold_dir
    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=gold)
    assert result["status"] == "skipped"
    assert result["reason"] == "user_deleted"
    assert not user_gold_dir(gold, alice.id).exists()


def test_a_user_without_silver_loses_its_gold_and_its_state_row(
    airflow_harness: AirflowTaskHarness, clock: list[datetime]
) -> None:
    alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    bob_bytes = _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)
    with airflow_harness.session_factory() as db:
        db.add(GoldBuildState(user_id=alice.id, built_input_fingerprint="g1:1:x", built_at=T0))
        db.add(GoldBuildState(user_id=bob.id, built_input_fingerprint="g1:2:y", built_at=T0))
        db.execute(delete(Stage).where(Stage.project_id.in_(_project_ids(db, alice.id))))
        db.commit()

    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=gold)

    assert result == {
        "status": "skipped",
        "reason": "no_silver",
        "user_id": str(alice.id),
        "gold_removed": True,
    }
    assert not user_gold_dir(gold, alice.id).exists()
    assert _state(airflow_harness, alice.id) is None
    assert _state(airflow_harness, bob.id) is not None
    assert user_gold_db_path(gold, bob.id).read_bytes() == bob_bytes


def _project_ids(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    return list(db.scalars(select(Project.id).where(Project.owner_user_id == user_id)))


def test_a_stage_missing_under_an_unchanged_key_keeps_the_user_in_retry(
    airflow_harness: AirflowTaskHarness, clock: list[datetime], fake_dbt: None
) -> None:
    h = airflow_harness
    user = h.create_user("missing-silver@example.com")
    project = h.create_project(user.id)
    for name in ("a", "b", "c"):
        h.ingest_sample_stage(project, name=name)
    missing = h.ingest_sample_stage(project, name="missing")
    h.store.delete(missing.silver_object_key)
    with h.session_factory() as db:
        db.add(GoldBuildState(user_id=user.id, built_input_fingerprint="g1:old", built_at=T0))
        db.commit()

    result = build_user_gold(_runtime(h), user.id, gold_dir=h.gold_dir)

    assert result["status"] == "success"
    assert result["skipped_count"] == 1
    assert user_gold_db_path(h.gold_dir, user.id).is_file()
    state = _state(h, user.id)
    assert state is not None
    assert state.built_input_fingerprint == "g1:old"
    assert state.last_error_class == "SilverMissing"
    assert state.consecutive_failures == 1
    assert _aware(state.next_attempt_at) == T0 + timedelta(minutes=2)
    with h.session_factory() as db:
        assert plan_gold_builds(db, h.store, now=T0 + timedelta(minutes=1)) == []
        assert plan_gold_builds(db, h.store, now=T0 + timedelta(minutes=3)) == [user.id]


def _db_error(kind: type[Exception]) -> Exception:
    if kind is IntegrityError:
        return IntegrityError("write", {}, Exception("fk"))
    return StaleDataError("row vanished")


def _delete_account(h: AirflowTaskHarness, user_id: uuid.UUID) -> None:
    with h.session_factory() as db:
        db.execute(delete(GoldBuildState).where(GoldBuildState.user_id == user_id))
        db.execute(delete(Stage).where(Stage.project_id.in_(_project_ids(db, user_id))))
        db.execute(delete(Project).where(Project.owner_user_id == user_id))
        db.execute(delete(User).where(User.id == user_id))
        db.commit()


@pytest.mark.parametrize("kind", [IntegrityError, StaleDataError])
def test_a_state_write_error_with_the_user_still_present_is_raised_and_keeps_the_gold(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    fake_dbt: None,
    monkeypatch: pytest.MonkeyPatch,
    kind: type[Exception],
) -> None:
    alice, _ = _two_users(airflow_harness)

    def _fail(*_: Any, **__: Any) -> None:
        raise _db_error(kind)

    monkeypatch.setattr(user_build.build_state, "record_build_success", _fail)
    with pytest.raises(kind):
        build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert user_gold_db_path(airflow_harness.gold_dir, alice.id).is_file()


def test_a_stale_state_row_after_an_account_deletion_removes_the_gold(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    fake_dbt: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)

    def _deleted_meanwhile(*_: Any, **__: Any) -> None:
        _delete_account(airflow_harness, alice.id)
        raise StaleDataError("row vanished")

    monkeypatch.setattr(user_build.build_state, "record_build_success", _deleted_meanwhile)
    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert result["reason"] == "user_deleted"
    assert not user_gold_dir(airflow_harness.gold_dir, alice.id).exists()


@pytest.mark.parametrize("kind", [IntegrityError, StaleDataError])
def test_an_attempt_start_error_after_an_account_deletion_skips_the_user(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
    kind: type[Exception],
) -> None:
    alice, _ = _two_users(airflow_harness)
    _write_marker_db(user_gold_db_path(airflow_harness.gold_dir, alice.id), stages=1)

    def _deleted_meanwhile(*_: Any, **__: Any) -> None:
        _delete_account(airflow_harness, alice.id)
        raise _db_error(kind)

    monkeypatch.setattr(user_build.build_state, "record_attempt_start", _deleted_meanwhile)
    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert result["reason"] == "user_deleted"
    assert not user_gold_dir(airflow_harness.gold_dir, alice.id).exists()


def test_an_attempt_start_error_with_the_user_present_is_raised(
    airflow_harness: AirflowTaskHarness,
    clock: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice, _ = _two_users(airflow_harness)
    kept = _write_marker_db(user_gold_db_path(airflow_harness.gold_dir, alice.id), stages=1)

    def _fail(*_: Any, **__: Any) -> None:
        raise _db_error(IntegrityError)

    monkeypatch.setattr(user_build.build_state, "record_attempt_start", _fail)
    with pytest.raises(IntegrityError):
        build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert user_gold_db_path(airflow_harness.gold_dir, alice.id).read_bytes() == kept
