from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any

import duckdb
import pytest
from botocore.exceptions import ClientError
from trip_api.config import Settings
from trip_api.gold_sync import ensure_local_gold_duckdb, gold_local_path, reset_gold_sync_cache
from trip_object_store import S3ObjectStore, gold_user_key

USER_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
USER_B = uuid.UUID("22222222-2222-4222-8222-222222222222")


def _duckdb_bytes(tmp_dir: Path, marker: int) -> bytes:
    db_file = tmp_dir / f"src_{uuid.uuid4().hex}.duckdb"
    con = duckdb.connect(str(db_file))
    try:
        con.execute("CREATE TABLE t_ver (v INTEGER)")
        con.execute("INSERT INTO t_ver VALUES (?)", [marker])
        con.execute("CHECKPOINT;")
    finally:
        con.close()
    return db_file.read_bytes()


def _marker(path: Path) -> int:
    con = duckdb.connect(str(path), read_only=True)
    try:
        row = con.execute("SELECT v FROM t_ver").fetchone()
        assert row is not None
        return int(row[0])
    finally:
        con.close()


class _Body:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def iter_chunks(self, chunk_size: int = 65536) -> Any:
        for idx in range(0, len(self._payload), chunk_size):
            yield self._payload[idx : idx + chunk_size]

    def close(self) -> None:
        return None


class _RecordingClient:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.head_keys: list[str] = []
        self.get_keys: list[str] = []
        self.get_gate: dict[str, threading.Event] = {}
        self.get_started: dict[str, threading.Event] = {}

    def _missing(self, op: str) -> ClientError:
        return ClientError(
            {
                "Error": {"Code": "404", "Message": "Not Found"},
                "ResponseMetadata": {"HTTPStatusCode": 404},
            },
            op,
        )

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        _ = Bucket
        self.head_keys.append(Key)
        if Key not in self.objects:
            raise self._missing("HeadObject")
        payload, etag = self.objects[Key]
        return {"ETag": etag, "ContentLength": len(payload)}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        _ = Bucket
        self.get_keys.append(Key)
        started = self.get_started.get(Key)
        if started is not None:
            started.set()
        gate = self.get_gate.get(Key)
        if gate is not None:
            assert gate.wait(timeout=10)
        if Key not in self.objects:
            raise self._missing("GetObject")
        payload, etag = self.objects[Key]
        return {"Body": _Body(payload), "ETag": etag}


def _settings(gold_dir: Path, **overrides: Any) -> Settings:
    return Settings(
        app_env="test",
        object_store_backend="s3",
        gold_output_dir=str(gold_dir),
        gold_sync_interval_s=0.0,
        s3_access_key_id="test",
        s3_secret_access_key="test",
        s3_bucket="trip-test-bucket",
        **overrides,
    )


def _store(client: _RecordingClient) -> S3ObjectStore:
    store = S3ObjectStore(
        endpoint_url="http://localhost:9000",
        access_key_id="test",
        secret_access_key="test",
        bucket="trip-test-bucket",
        region="us-east-1",
    )
    store.client = client
    return store


@pytest.fixture(autouse=True)
def _reset_sync_state() -> None:
    reset_gold_sync_cache()


def test_local_path_is_per_user_under_the_gold_output_dir(tmp_path: Path) -> None:
    cfg = _settings(tmp_path / "gold")
    assert gold_local_path(cfg, USER_A) == tmp_path / "gold" / "users" / str(USER_A) / (
        "trip_analytics.duckdb"
    )
    assert gold_local_path(cfg, USER_A) != gold_local_path(cfg, USER_B)


def test_user_a_sync_only_touches_the_key_and_path_of_user_a(tmp_path: Path) -> None:
    client = _RecordingClient()
    client.objects[gold_user_key(USER_A)] = (_duckdb_bytes(tmp_path, 1), '"etag-a"')
    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 2), '"etag-b"')
    cfg = _settings(tmp_path / "gold")

    path = ensure_local_gold_duckdb(_store(client), cfg, USER_A)

    assert path == gold_local_path(cfg, USER_A)
    assert _marker(path) == 1
    assert set(client.head_keys) == {gold_user_key(USER_A)}
    assert set(client.get_keys) == {gold_user_key(USER_A)}
    assert not gold_local_path(cfg, USER_B).exists()
    assert not (tmp_path / "gold" / "users" / str(USER_B)).exists()


def test_user_without_a_published_gold_never_falls_back_to_another_users_file(
    tmp_path: Path,
) -> None:
    client = _RecordingClient()
    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 2), '"etag-b"')
    cfg = _settings(tmp_path / "gold")

    path = ensure_local_gold_duckdb(_store(client), cfg, USER_A)

    assert path == gold_local_path(cfg, USER_A)
    assert not path.exists()
    assert client.get_keys == []
    assert client.head_keys == [gold_user_key(USER_A)]


def test_each_user_gets_an_independent_etag_state(tmp_path: Path) -> None:
    client = _RecordingClient()
    client.objects[gold_user_key(USER_A)] = (_duckdb_bytes(tmp_path, 1), '"etag-a"')
    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 2), '"etag-b"')
    cfg = _settings(tmp_path / "gold")
    store = _store(client)

    path_a = ensure_local_gold_duckdb(store, cfg, USER_A)
    path_b = ensure_local_gold_duckdb(store, cfg, USER_B)
    assert (_marker(path_a), _marker(path_b)) == (1, 2)
    assert len(client.get_keys) == 2

    ensure_local_gold_duckdb(store, cfg, USER_A)
    ensure_local_gold_duckdb(store, cfg, USER_B)
    assert len(client.get_keys) == 2

    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 3), '"etag-b2"')
    ensure_local_gold_duckdb(store, cfg, USER_A)
    assert len(client.get_keys) == 2
    assert _marker(ensure_local_gold_duckdb(store, cfg, USER_B)) == 3
    assert _marker(path_a) == 1


def test_a_slow_download_for_one_user_does_not_block_another_user(tmp_path: Path) -> None:
    client = _RecordingClient()
    key_a = gold_user_key(USER_A)
    client.objects[key_a] = (_duckdb_bytes(tmp_path, 1), '"etag-a"')
    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 2), '"etag-b"')
    client.get_gate[key_a] = threading.Event()
    client.get_started[key_a] = threading.Event()
    cfg = _settings(tmp_path / "gold")
    store = _store(client)

    worker = threading.Thread(target=ensure_local_gold_duckdb, args=(store, cfg, USER_A))
    worker.start()
    try:
        assert client.get_started[key_a].wait(timeout=10)
        path_b = ensure_local_gold_duckdb(store, cfg, USER_B)
        assert _marker(path_b) == 2
    finally:
        client.get_gate[key_a].set()
        worker.join(timeout=10)
    assert not worker.is_alive()
    assert _marker(gold_local_path(cfg, USER_A)) == 1


def test_a_read_only_gold_volume_returns_the_users_path_without_s3_calls(tmp_path: Path) -> None:
    client = _RecordingClient()
    client.objects[gold_user_key(USER_A)] = (_duckdb_bytes(tmp_path, 1), '"etag-a"')
    gold_dir = tmp_path / "gold"
    gold_dir.mkdir()
    gold_dir.chmod(0o555)
    try:
        path = ensure_local_gold_duckdb(_store(client), _settings(gold_dir), USER_A)
    finally:
        gold_dir.chmod(0o755)
    assert path == gold_dir / "users" / str(USER_A) / "trip_analytics.duckdb"
    assert client.head_keys == []


@pytest.mark.parametrize("bad", ["../" + str(USER_B), str(USER_A), "", "a/b"])
def test_a_non_uuid_user_id_is_rejected_before_any_path_or_key_is_built(
    tmp_path: Path, bad: str
) -> None:
    client = _RecordingClient()
    cfg = _settings(tmp_path / "gold")
    with pytest.raises(TypeError):
        ensure_local_gold_duckdb(_store(client), cfg, bad)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        gold_local_path(cfg, bad)  # type: ignore[arg-type]
    assert client.head_keys == []
    assert not (tmp_path / "gold").exists()


def test_corrupt_download_keeps_the_stale_file_of_that_user_only(tmp_path: Path) -> None:
    client = _RecordingClient()
    client.objects[gold_user_key(USER_A)] = (_duckdb_bytes(tmp_path, 1), '"etag-a"')
    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 2), '"etag-b"')
    cfg = _settings(tmp_path / "gold")
    store = _store(client)
    path_a = ensure_local_gold_duckdb(store, cfg, USER_A)
    path_b = ensure_local_gold_duckdb(store, cfg, USER_B)

    client.objects[gold_user_key(USER_A)] = (b"NOT_A_DUCKDB_FILE", '"etag-bad"')
    ensure_local_gold_duckdb(store, cfg, USER_A)

    assert _marker(path_a) == 1
    assert _marker(path_b) == 2
    assert not list((tmp_path / "gold").rglob(".trip_analytics.duckdb.tmp.*"))
