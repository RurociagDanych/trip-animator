from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from conftest import SAMPLE_GPX, FakeObjectStore
from sqlalchemy import select
from test_airflow_tasks import _write_minimal_marts
from trip_airflow.dbt_gold import materialize_gold_marts, validate_gold_marts
from trip_airflow.gold.build_lock import user_build_lock
from trip_airflow.gold.cleanup import (
    delete_user_gold,
    remove_legacy_shared_gold,
    remove_orphan_user_dirs,
)
from trip_airflow.gold.layout import user_gold_db_path, user_gold_dir
from trip_airflow.gold.publish import publish_gold_duckdb
from trip_airflow.gold.refs import _list_active_stage_silver_refs, list_users_with_silver
from trip_airflow.gold.user_build import build_user_gold
from trip_airflow.runtime import AirflowRuntime
from trip_api.db import Stage, User
from trip_object_store import (
    LEGACY_SHARED_GOLD_KEY,
    LocalObjectStore,
    ObjectInfo,
    S3ObjectStore,
    gold_user_candidate_key,
    gold_user_key,
    gold_user_prefix,
)

if TYPE_CHECKING:
    from conftest import AirflowTaskHarness


class _MemoryS3Store(S3ObjectStore):
    def __init__(self, inner: LocalObjectStore) -> None:
        self.inner = inner
        self.blobs: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail_copy_for: str | None = None

    def get_bytes(self, key: str) -> bytes:
        return self.inner.get_bytes(key)

    def put_bytes(self, key: str, data: bytes, **_: Any) -> None:
        self.inner.put_bytes(key, data)

    def put_file(self, key: str, source: Path, **_: Any) -> None:
        self.calls.append(("put_file", key))
        self.blobs[key] = source.read_bytes()

    def get_file(self, key: str, dest: Path) -> None:
        self.calls.append(("get_file", key))
        if key not in self.blobs:
            raise FileNotFoundError(key)
        dest.write_bytes(self.blobs[key])

    def copy(self, src_key: str, dst_key: str, **_: Any) -> None:
        self.calls.append(("copy", dst_key))
        if self.fail_copy_for is not None and self.fail_copy_for in dst_key:
            raise RuntimeError("copy failed")
        self.blobs[dst_key] = self.blobs[src_key]

    def delete(self, key: str) -> None:
        self.calls.append(("delete", key))
        self.blobs.pop(key, None)

    def exists(self, key: str) -> bool:
        return key in self.blobs

    def iter_objects(self, prefix: str = "") -> Iterator[ObjectInfo]:
        if prefix.startswith("silver/"):
            yield from self.inner.iter_objects(prefix)
            return
        for key in sorted(self.blobs):
            if key.startswith(prefix):
                yield ObjectInfo(key=key, size=len(self.blobs[key]), last_modified=None, etag=None)


def _runtime(h: AirflowTaskHarness, store: Any = None) -> AirflowRuntime:
    return AirflowRuntime(
        settings=h.settings,
        engine=h.engine,
        session_factory=h.session_factory,
        store=store if store is not None else h.store,
    )


def _two_users(h: AirflowTaskHarness) -> tuple[User, User]:
    alice = h.create_user("alice@example.com")
    bob = h.create_user("bob@example.com")
    h.ingest_sample_stage(h.create_project(alice.id, "A trip"), name="A1")
    h.ingest_sample_stage(h.create_project(bob.id, "B trip"), name="B1")
    h.ingest_sample_stage(
        h.create_project(bob.id, "B trip 2"),
        name="B2",
        gpx_bytes=SAMPLE_GPX.replace(b"2000-01-01T08:", b"2000-01-02T09:"),
    )
    return alice, bob


@pytest.fixture
def fake_dbt(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []

    def _fake_run(silver_glob: str, out_dir: Path, **kwargs: Any) -> dict[str, Any]:
        files = sorted(Path(silver_glob).parent.parent.rglob("*.parquet"))
        runs.append({"glob": silver_glob, "out_dir": out_dir, "files": files, **kwargs})
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=len(files))
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    return runs


def _write_marker_db(path: Path, stages: int, *, schema_version: int | None = None) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_minimal_marts(path, stages=stages, schema_version=schema_version)
    return path.read_bytes()


def test_refs_list_only_the_stages_of_projects_owned_by_the_user(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, bob = _two_users(airflow_harness)
    with airflow_harness.session_factory() as db:
        alice_refs = _list_active_stage_silver_refs(db, alice.id)
        bob_refs = _list_active_stage_silver_refs(db, bob.id)
        assert len(alice_refs) == 1
        assert len(bob_refs) == 2
        assert not {r.stage_id for r in alice_refs} & {r.stage_id for r in bob_refs}
        assert _list_active_stage_silver_refs(db, uuid.uuid4()) == []
        assert set(list_users_with_silver(db)) == {alice.id, bob.id}


def test_users_without_silver_are_not_listed(airflow_harness: AirflowTaskHarness) -> None:
    alice, _ = _two_users(airflow_harness)
    airflow_harness.create_user("empty@example.com")
    with airflow_harness.session_factory() as db:
        assert alice.id in list_users_with_silver(db)
        assert len(list_users_with_silver(db)) == 2


def test_materialize_builds_only_the_users_stages_into_the_users_directory(
    airflow_harness: AirflowTaskHarness, fake_dbt: list[dict[str, Any]]
) -> None:
    alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    with airflow_harness.session_factory() as db:
        result = materialize_gold_marts(db, airflow_harness.store, bob.id, gold_dir=gold)
    assert result["silver_count"] == 2
    assert user_gold_db_path(gold, bob.id).is_file()
    assert (user_gold_dir(gold, bob.id) / ".silver_cache").is_dir()
    assert not user_gold_dir(gold, alice.id).exists()
    assert not (gold / "trip_analytics.duckdb").exists()
    assert not (gold / ".silver_cache").exists()
    assert len(fake_dbt[0]["files"]) == 2
    assert str(user_gold_dir(gold, bob.id)) in fake_dbt[0]["glob"]
    validated = validate_gold_marts(user_id=bob.id, gold_dir=gold, expected_stage_count=2)
    assert validated["stage_count"] == 2


def test_a_failed_build_of_one_user_leaves_every_other_users_file_untouched(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    bob_bytes = _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)
    alice_bytes = _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)

    def _boom(*_: Any, **__: Any) -> dict[str, Any]:
        raise RuntimeError("dbt exploded")

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _boom)
    with airflow_harness.session_factory() as db, pytest.raises(RuntimeError, match="exploded"):
        materialize_gold_marts(db, airflow_harness.store, alice.id, gold_dir=gold)

    assert user_gold_db_path(gold, alice.id).read_bytes() == alice_bytes
    assert user_gold_db_path(gold, bob.id).read_bytes() == bob_bytes
    assert not list(gold.rglob(".trip_analytics.duckdb.tmp.*"))


def test_a_validation_failure_for_one_user_keeps_that_users_previous_file(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    previous = _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    bob_bytes = _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)

    def _wrong_count(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=7)
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _wrong_count)
    with airflow_harness.session_factory() as db, pytest.raises(ValueError, match="row count"):
        materialize_gold_marts(db, airflow_harness.store, alice.id, gold_dir=gold)

    assert user_gold_db_path(gold, alice.id).read_bytes() == previous
    assert user_gold_db_path(gold, bob.id).read_bytes() == bob_bytes


def test_the_seed_comes_from_the_users_own_object_only(
    airflow_harness: AirflowTaskHarness, fake_dbt: list[dict[str, Any]]
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    store.blobs[gold_user_key(bob.id)] = b"bob-bytes"
    store.blobs[gold_user_key(alice.id)] = _write_marker_db(
        airflow_harness.gold_dir.parent / "seed.duckdb", stages=1
    )
    with airflow_harness.session_factory() as db:
        materialize_gold_marts(db, store, alice.id, gold_dir=airflow_harness.gold_dir)
    assert [c for c in store.calls if c[0] == "get_file"] == [("get_file", gold_user_key(alice.id))]


def test_forced_full_refresh_is_decided_per_user_file(
    airflow_harness: AirflowTaskHarness, fake_dbt: list[dict[str, Any]]
) -> None:
    alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    _write_marker_db(user_gold_db_path(gold, bob.id), stages=2, schema_version=0)
    with airflow_harness.session_factory() as db:
        materialize_gold_marts(db, airflow_harness.store, alice.id, gold_dir=gold)
        materialize_gold_marts(db, airflow_harness.store, bob.id, gold_dir=gold)
    assert [run["full_refresh"] for run in fake_dbt] == [False, True]


def test_publish_uploads_a_candidate_copies_it_and_removes_the_candidate(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    data = _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    store.blobs[gold_user_key(bob.id)] = b"bob-object"

    result = publish_gold_duckdb(store, alice.id, gold_dir=gold)

    assert result["published"] is True
    assert result["key"] == gold_user_key(alice.id)
    assert store.blobs[gold_user_key(alice.id)] == data
    assert store.blobs[gold_user_key(bob.id)] == b"bob-object"
    assert not [k for k in store.blobs if "/candidates/" in k]
    kinds = [c[0] for c in store.calls]
    assert kinds == ["put_file", "copy", "delete"]
    candidate = store.calls[0][1]
    assert candidate.startswith(gold_user_prefix(alice.id) + "candidates/")


def test_a_failed_publish_removes_the_candidate_and_touches_no_other_user(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    bob_local = _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)
    store.blobs[gold_user_key(bob.id)] = b"bob-object"
    store.blobs[gold_user_key(alice.id)] = b"alice-old"
    store.fail_copy_for = str(alice.id)

    with pytest.raises(RuntimeError, match="copy failed"):
        publish_gold_duckdb(store, alice.id, gold_dir=gold)

    assert store.blobs == {
        gold_user_key(bob.id): b"bob-object",
        gold_user_key(alice.id): b"alice-old",
    }
    assert user_gold_db_path(gold, bob.id).read_bytes() == bob_local
    assert all(not (c[0] != "delete" and str(bob.id) in c[1]) for c in store.calls), (
        "publish for one user must not address another user's keys"
    )


def test_publish_validates_the_local_file_before_uploading_anything(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, _ = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    path = user_gold_db_path(airflow_harness.gold_dir, alice.id)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a duckdb file")

    with pytest.raises(Exception):  # noqa: B017, PT011
        publish_gold_duckdb(store, alice.id, gold_dir=airflow_harness.gold_dir)

    assert store.calls == []


def test_publish_is_a_no_op_for_a_local_store(airflow_harness: AirflowTaskHarness) -> None:
    alice, _ = _two_users(airflow_harness)
    _write_marker_db(user_gold_db_path(airflow_harness.gold_dir, alice.id), stages=1)
    result = publish_gold_duckdb(airflow_harness.store, alice.id, gold_dir=airflow_harness.gold_dir)
    assert result == {"published": False}


def test_build_user_gold_builds_validates_and_publishes_one_user(
    airflow_harness: AirflowTaskHarness, fake_dbt: list[dict[str, Any]]
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    result = build_user_gold(
        _runtime(airflow_harness, store), bob.id, gold_dir=airflow_harness.gold_dir
    )
    assert result["status"] == "success"
    assert result["user_id"] == str(bob.id)
    assert result["stage_count"] == 2
    assert result["published"] is True
    assert set(store.blobs) == {gold_user_key(bob.id)}
    assert not user_gold_dir(airflow_harness.gold_dir, alice.id).exists()


def test_build_user_gold_skips_a_user_whose_build_lock_is_held(
    airflow_harness: AirflowTaskHarness,
    fake_dbt: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    @contextmanager
    def _held(_engine: Any, _user_id: uuid.UUID) -> Iterator[bool]:
        yield False

    monkeypatch.setattr("trip_airflow.gold.user_build.user_build_lock", _held)
    alice, _ = _two_users(airflow_harness)
    result = build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert result == {"status": "skipped", "reason": "build_in_progress", "user_id": str(alice.id)}
    assert fake_dbt == []


def test_build_user_gold_releases_the_lock_when_the_build_fails(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    events: list[str] = []

    @contextmanager
    def _tracking(_engine: Any, _user_id: uuid.UUID) -> Iterator[bool]:
        events.append("acquired")
        try:
            yield True
        finally:
            events.append("released")

    def _boom(*_: Any, **__: Any) -> dict[str, Any]:
        raise RuntimeError("dbt exploded")

    monkeypatch.setattr("trip_airflow.gold.user_build.user_build_lock", _tracking)
    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _boom)
    alice, _ = _two_users(airflow_harness)
    with pytest.raises(RuntimeError):
        build_user_gold(_runtime(airflow_harness), alice.id, gold_dir=airflow_harness.gold_dir)
    assert events == ["acquired", "released"]


def test_build_user_gold_skips_a_user_that_no_longer_exists(
    airflow_harness: AirflowTaskHarness, fake_dbt: list[dict[str, Any]]
) -> None:
    result = build_user_gold(
        _runtime(airflow_harness), uuid.uuid4(), gold_dir=airflow_harness.gold_dir
    )
    assert result["status"] == "skipped"
    assert result["reason"] == "user_missing"
    assert fake_dbt == []


def test_account_deleted_during_the_build_removes_the_published_gold(
    airflow_harness: AirflowTaskHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    other_local = _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)
    store.blobs[gold_user_key(bob.id)] = b"bob-object"

    def _delete_account_while_building(silver_glob: str, out_dir: Path, **_: Any) -> dict[str, Any]:
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=1)
        with airflow_harness.session_factory() as db:
            user = db.scalar(select(User).where(User.id == alice.id))
            assert user is not None
            db.query(Stage).delete()
            db.delete(user)
            db.commit()
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _delete_account_while_building)
    result = build_user_gold(_runtime(airflow_harness, store), alice.id, gold_dir=gold)

    assert result["status"] == "skipped"
    assert result["reason"] == "user_deleted"
    assert not user_gold_dir(gold, alice.id).exists()
    assert not [k for k in store.blobs if k.startswith(gold_user_prefix(alice.id))]
    assert store.blobs[gold_user_key(bob.id)] == b"bob-object"
    assert user_gold_db_path(gold, bob.id).read_bytes() == other_local


def test_delete_user_gold_removes_only_the_prefix_and_directory_of_that_user(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, bob = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    _write_marker_db(user_gold_db_path(gold, bob.id), stages=2)
    store.blobs[gold_user_key(alice.id)] = b"a"
    store.blobs[gold_user_candidate_key(alice.id, uuid.uuid4())] = b"c"
    store.blobs[gold_user_key(bob.id)] = b"b"

    delete_user_gold(store, alice.id, gold_dir=gold)

    assert set(store.blobs) == {gold_user_key(bob.id)}
    assert not user_gold_dir(gold, alice.id).exists()
    assert user_gold_db_path(gold, bob.id).is_file()


def test_orphan_sweep_removes_directories_of_users_that_no_longer_exist(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, bob = _two_users(airflow_harness)
    gold = airflow_harness.gold_dir
    gone = uuid.uuid4()
    for user_id in (alice.id, bob.id, gone):
        _write_marker_db(user_gold_db_path(gold, user_id), stages=1)
    (gold / "users" / "not-a-uuid").mkdir()
    (gold / "users" / "stray.txt").write_text("x")

    with airflow_harness.session_factory() as db:
        removed = remove_orphan_user_dirs(db, gold)

    assert removed == [str(gone)]
    assert not user_gold_dir(gold, gone).exists()
    assert user_gold_dir(gold, alice.id).is_dir()
    assert user_gold_dir(gold, bob.id).is_dir()
    assert (gold / "users" / "not-a-uuid").is_dir()
    assert (gold / "users" / "stray.txt").is_file()


def test_orphan_sweep_refuses_to_remove_anything_when_the_users_table_is_empty(
    airflow_harness: AirflowTaskHarness,
) -> None:
    gold = airflow_harness.gold_dir
    ghost = uuid.uuid4()
    _write_marker_db(user_gold_db_path(gold, ghost), stages=1)
    with airflow_harness.session_factory() as db:
        assert db.scalar(select(User.id).limit(1)) is None
        assert remove_orphan_user_dirs(db, gold) == []
    assert user_gold_dir(gold, ghost).is_dir()


def test_legacy_shared_gold_is_removed_once_and_per_user_files_stay(
    airflow_harness: AirflowTaskHarness,
) -> None:
    alice, _ = _two_users(airflow_harness)
    store = _MemoryS3Store(airflow_harness.store)
    gold = airflow_harness.gold_dir
    _write_marker_db(gold / "trip_analytics.duckdb", stages=3)
    (gold / "trip_analytics.duckdb.wal").write_bytes(b"w")
    (gold / ".silver_cache" / "p").mkdir(parents=True)
    (gold / ".silver_cache" / "p" / "s.parquet").write_bytes(b"p")
    (gold / ".silver_cache_manifest.json").write_text("{}")
    _write_marker_db(user_gold_db_path(gold, alice.id), stages=1)
    store.blobs[LEGACY_SHARED_GOLD_KEY] = b"legacy"
    store.blobs[gold_user_key(alice.id)] = b"alice"

    first = remove_legacy_shared_gold(store, gold_dir=gold)
    second = remove_legacy_shared_gold(store, gold_dir=gold)

    assert first["object_removed"] is True
    assert second["object_removed"] is False
    assert not (gold / "trip_analytics.duckdb").exists()
    assert not (gold / "trip_analytics.duckdb.wal").exists()
    assert not (gold / ".silver_cache").exists()
    assert not (gold / ".silver_cache_manifest.json").exists()
    assert user_gold_db_path(gold, alice.id).is_file()
    assert set(store.blobs) == {gold_user_key(alice.id)}


def test_legacy_cleanup_on_a_local_store_only_touches_local_files(
    airflow_harness: AirflowTaskHarness,
) -> None:
    gold = airflow_harness.gold_dir
    _write_marker_db(gold / "trip_analytics.duckdb", stages=3)
    result = remove_legacy_shared_gold(FakeObjectStore(), gold_dir=gold)
    assert result["local_removed"] is True
    assert not (gold / "trip_analytics.duckdb").exists()


def test_the_build_lock_is_a_no_op_that_grants_on_sqlite(
    airflow_harness: AirflowTaskHarness,
) -> None:
    with user_build_lock(airflow_harness.engine, uuid.uuid4()) as acquired:
        assert acquired is True
