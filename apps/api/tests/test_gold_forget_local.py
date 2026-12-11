from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from test_gold_per_user_sync import (
    USER_A,
    USER_B,
    _duckdb_bytes,
    _RecordingClient,
    _settings,
    _store,
)
from trip_api import gold_sync
from trip_api.gold_sync import (
    ensure_local_gold_duckdb,
    forget_local_gold,
    gold_local_path,
    reset_gold_sync_cache,
)
from trip_api.routers import auth
from trip_object_store import gold_user_key

if TYPE_CHECKING:
    from conftest import HarnessFactory


@pytest.fixture(autouse=True)
def _reset_sync_state() -> None:
    reset_gold_sync_cache()


def _synced_both(tmp_path: Path) -> tuple[Any, Any]:
    client = _RecordingClient()
    client.objects[gold_user_key(USER_A)] = (_duckdb_bytes(tmp_path, 1), '"etag-a"')
    client.objects[gold_user_key(USER_B)] = (_duckdb_bytes(tmp_path, 2), '"etag-b"')
    cfg = _settings(tmp_path / "gold")
    store = _store(client)
    ensure_local_gold_duckdb(store, cfg, USER_A)
    ensure_local_gold_duckdb(store, cfg, USER_B)
    return cfg, store


def test_forgetting_a_user_removes_only_that_users_local_copy_and_state(tmp_path: Path) -> None:
    cfg, _store_ = _synced_both(tmp_path)
    assert gold_local_path(cfg, USER_A).is_file()

    forget_local_gold(cfg, USER_A)

    assert not gold_local_path(cfg, USER_A).parent.exists()
    assert gold_local_path(cfg, USER_B).is_file()
    assert all(key[1] != USER_A for key in gold_sync._sync_states)
    assert USER_A not in gold_sync._user_locks
    assert USER_B in gold_sync._user_locks


def test_forgetting_a_user_leaves_a_read_only_gold_volume_untouched(tmp_path: Path) -> None:
    cfg, _store_ = _synced_both(tmp_path)
    user_dir = gold_local_path(cfg, USER_A).parent
    user_dir.chmod(0o555)
    try:
        forget_local_gold(cfg, USER_A)
    finally:
        user_dir.chmod(0o755)
    assert gold_local_path(cfg, USER_A).is_file()


def test_forgetting_a_user_is_a_no_op_for_the_local_backend(tmp_path: Path) -> None:
    cfg, _store_ = _synced_both(tmp_path)
    local_cfg = cfg.model_copy(update={"object_store_backend": "local"})
    forget_local_gold(local_cfg, USER_A)
    assert gold_local_path(cfg, USER_A).is_file()


def test_forgetting_a_user_without_a_local_copy_does_not_raise(tmp_path: Path) -> None:
    forget_local_gold(_settings(tmp_path / "gold"), USER_A)


def test_forgetting_a_user_never_raises_when_removal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _store_ = _synced_both(tmp_path)

    def _boom(*_: Any, **__: Any) -> None:
        raise OSError("disk error")

    monkeypatch.setattr(gold_sync.shutil, "rmtree", _boom)
    forget_local_gold(cfg, USER_A)


def test_delete_account_forgets_the_local_gold_copy_of_that_user(
    make_harness: HarnessFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = make_harness()
    user = harness.create_user("forget-me@example.com", "correct-horse-battery-staple")
    forgotten: list[Any] = []

    def _record(settings: Any, user_id: Any) -> None:
        forgotten.append(user_id)

    monkeypatch.setattr(auth, "forget_local_gold", _record)
    client, csrf = harness.login_client("forget-me@example.com", "correct-horse-battery-staple")
    try:
        resp = client.request(
            "DELETE",
            "/api/v1/auth/me",
            headers={"X-CSRF-Token": csrf},
            json={"current_password": "correct-horse-battery-staple"},
        )
    finally:
        client.close()

    assert resp.status_code == 204
    assert forgotten == [user.id]
