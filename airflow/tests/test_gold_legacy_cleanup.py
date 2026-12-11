from __future__ import annotations

import os
import uuid

from conftest import AirflowTaskHarness
from test_gold_per_user_build import _MemoryS3Store, _two_users, _write_marker_db
from trip_airflow.gold.cleanup import remove_legacy_shared_gold, remove_orphan_user_dirs
from trip_airflow.gold.layout import user_gold_db_path


def test_the_orphan_sweep_does_not_follow_a_symlink_named_like_a_user(
    airflow_harness: AirflowTaskHarness,
) -> None:
    _alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    users_root = gold / "users"
    target = users_root / "elsewhere"
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("keep")
    ghost = uuid.uuid4()
    os.symlink(target, users_root / str(ghost), target_is_directory=True)
    _write_marker_db(user_gold_db_path(gold, bob.id), stages=1)

    with airflow_harness.session_factory() as db:
        removed = remove_orphan_user_dirs(db, gold)

    assert removed == []
    assert (users_root / str(ghost)).is_symlink()
    assert (target / "keep.txt").read_text() == "keep"


def test_legacy_cleanup_removes_leftover_temp_files_at_the_gold_root(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, _bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    gold.mkdir(parents=True, exist_ok=True)
    (gold / ".trip_analytics.duckdb.tmp.abc123").write_bytes(b"synced")
    (gold / ".trip_analytics.duckdb.tmp.def456").write_bytes(b"partial")
    own = user_gold_db_path(gold, alice.id)
    _write_marker_db(own, stages=1)
    user_tmp = own.parent / ".trip_analytics.duckdb.tmp.live"
    user_tmp.write_bytes(b"in-flight")

    result = remove_legacy_shared_gold(store, gold_dir=gold)

    assert result["local_removed"] is True
    assert list(gold.glob(".trip_analytics.duckdb.tmp.*")) == []
    assert own.is_file()
    assert user_tmp.is_file()
