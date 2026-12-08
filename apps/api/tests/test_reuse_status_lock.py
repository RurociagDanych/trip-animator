from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from test_library_projects import _seed_standalone_original
from test_postgres_concurrency import (
    _create_pg_user,
    _login_pg_client,
    pg_app_factory,  # noqa: F401  # registers the isolated PostgreSQL application fixture
    pg_temp_db_url,  # noqa: F401  # registers the disposable database fixture dependency
)

pytestmark = pytest.mark.postgres

STATUS_URL = "/api/v1/vault/activities/reuse-status"


def test_parallel_reuse_status_requests_read_objects_only_once(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_app = request.getfixturevalue("pg_app_factory")
    app, _, engine, sf, store = build_app()
    user = _create_pg_user(sf, "lock@example.test")
    ids = [
        _seed_standalone_original(SimpleNamespace(store=store, session_factory=sf), user.id)[0]
        for _ in range(2)
    ]
    body = {"activity_ids": [str(i) for i in ids]}
    first, first_csrf = _login_pg_client(app, user.email)
    second, second_csrf = _login_pg_client(app, user.email)
    reading = threading.Event()
    release = threading.Event()
    reads: list[str] = []
    real_get = store.get_bytes

    def blocking_get(key: str) -> bytes:
        reads.append(key)
        reading.set()
        assert release.wait(30)
        return real_get(key)

    monkeypatch.setattr(store, "get_bytes", blocking_get)
    results: dict[str, Any] = {}

    def run_first() -> None:
        results["first"] = first.post(STATUS_URL, json=body, headers={"X-CSRF-Token": first_csrf})

    worker = threading.Thread(target=run_first)
    worker.start()
    try:
        assert reading.wait(30)
        with engine.connect() as conn:
            idle = conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND state = 'idle in transaction'"
                )
            ).scalar_one()
        assert idle == 0
        blocked = second.post(STATUS_URL, json=body, headers={"X-CSRF-Token": second_csrf})
        assert blocked.status_code == 200, blocked.text
        assert set(blocked.json()["statuses"].values()) == {"waiting"}
        assert len(reads) == 1
    finally:
        release.set()
        worker.join(30)

    assert set(results["first"].json()["statuses"].values()) == {"ready"}
    after = second.post(STATUS_URL, json=body, headers={"X-CSRF-Token": second_csrf})
    assert set(after.json()["statuses"].values()) == {"ready"}
