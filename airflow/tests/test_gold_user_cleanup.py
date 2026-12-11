from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from sqlalchemy import select
from test_gold_per_user_build import (
    _MemoryS3Store,
    _runtime,
    _two_users,
    _write_marker_db,
)
from trip_airflow.gold import user_build
from trip_airflow.gold.layout import user_gold_db_path, user_gold_dir
from trip_airflow.gold.user_build import build_user_gold
from trip_api.db import Stage, User
from trip_object_store import gold_user_key, gold_user_prefix


def _delete_account(h: AirflowTaskHarness, user_id: uuid.UUID) -> None:
    with h.session_factory() as db:
        user = db.scalar(select(User).where(User.id == user_id))
        assert user is not None
        db.query(Stage).delete()
        db.delete(user)
        db.commit()


def test_a_failing_build_of_a_deleted_account_removes_its_gold(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    store.blobs[gold_user_key(alice.id)] = b"alice-object"
    store.blobs[gold_user_key(bob.id)] = b"bob-object"
    bob_local = _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)

    def _delete_account_then_fail(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        _delete_account(airflow_harness, alice.id)
        raise RuntimeError("dbt failed: Silver objects vanished with the account")

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _delete_account_then_fail)
    with pytest.raises(RuntimeError, match="dbt failed"):
        build_user_gold(_runtime(airflow_harness, store), alice.id, gold_dir=gold)

    assert not user_gold_dir(gold, alice.id).exists()
    assert not [k for k in store.blobs if k.startswith(gold_user_prefix(alice.id))]
    assert store.blobs[gold_user_key(bob.id)] == b"bob-object"
    assert user_gold_db_path(gold, bob.id).read_bytes() == bob_local


def test_a_failing_build_of_an_existing_account_keeps_its_gold_and_reraises(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, _bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    previous = _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    store.blobs[gold_user_key(alice.id)] = b"alice-object"

    def _fail(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        raise RuntimeError("dbt failed")

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fail)
    with pytest.raises(RuntimeError, match="dbt failed"):
        build_user_gold(_runtime(airflow_harness, store), alice.id, gold_dir=gold)

    assert user_gold_db_path(gold, alice.id).read_bytes() == previous
    assert store.blobs[gold_user_key(alice.id)] == b"alice-object"


def test_the_original_error_is_raised_even_when_the_existence_check_fails(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, _bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir

    def _fail(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        raise RuntimeError("dbt failed")

    calls = {"n": 0}
    real_exists = user_build._user_exists

    def _flaky_exists(*args: Any, **kwargs: Any) -> bool:
        calls["n"] += 1
        if calls["n"] > 1:
            raise ConnectionError("database went away")
        return real_exists(*args, **kwargs)

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fail)
    monkeypatch.setattr("trip_airflow.gold.user_build._user_exists", _flaky_exists)
    with pytest.raises(RuntimeError, match="dbt failed"):
        build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=gold)


def test_the_user_missing_skip_removes_a_gold_left_behind(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    _delete_account(airflow_harness, alice.id)
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    store.blobs[gold_user_key(alice.id)] = b"published-after-the-api-sweep"
    store.blobs[gold_user_key(bob.id)] = b"bob-object"

    result = build_user_gold(_runtime(airflow_harness, store), alice.id, gold_dir=gold)

    assert result["reason"] == "user_missing"
    assert not user_gold_dir(gold, alice.id).exists()
    assert not [k for k in store.blobs if k.startswith(gold_user_prefix(alice.id))]
    assert store.blobs[gold_user_key(bob.id)] == b"bob-object"
