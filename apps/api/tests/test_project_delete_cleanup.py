from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_postgres_concurrency import (  # noqa: F401  # registers isolated PostgreSQL fixtures
    pg_app_factory,
    pg_temp_db_url,
)
from trip_api.db import Project, RenderJob, RenderJobChunk

if TYPE_CHECKING:
    from conftest import AppHarness

_PASSWORD = "correct-horse-battery-staple"
_EXEC_ARN = "arn:aws:states:eu-central-1:000000000000:execution:test:1"


class _FakeRemoteBackend:
    name = "aws_sfn_lambda"
    is_remote = True

    def __init__(self, *, failing_cancels: frozenset[str] = frozenset()) -> None:
        self.cancelled: list[str] = []
        self.cleaned: list[uuid.UUID] = []
        self._failing_cancels = failing_cancels

    def cancel(self, execution_ref: str) -> None:
        if execution_ref in self._failing_cancels:
            raise RuntimeError("cancel failed")
        self.cancelled.append(execution_ref)

    def cleanup_staging(self, job_id: uuid.UUID) -> None:
        self.cleaned.append(job_id)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def api_harness(request: pytest.FixtureRequest, harness: AppHarness) -> AppHarness:
    """Run each test against SQLite and a migrated isolated PostgreSQL database."""
    if request.param == "sqlite":
        return harness
    factory = request.getfixturevalue("pg_app_factory")
    app, settings, engine, sessions, store = factory()
    return type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)


def _delete_project(harness: AppHarness, email: str, project_id: uuid.UUID) -> None:
    client, csrf = harness.login_client(email, _PASSWORD)
    try:
        resp = client.delete(f"/api/v1/projects/{project_id}", headers={"X-CSRF-Token": csrf})
        assert resp.status_code == 204, resp.text
    finally:
        client.close()


def _row_counts(harness: AppHarness) -> tuple[int, int]:
    with harness.session_factory() as db:
        jobs = db.scalar(select(func.count()).select_from(RenderJob))
        chunks = db.scalar(select(func.count()).select_from(RenderJobChunk))
    return int(jobs or 0), int(chunks or 0)


def _seed_remote_chunked_job(
    harness_sf: sessionmaker[Session],
    user_id: uuid.UUID,
    *,
    project_id: uuid.UUID | None = None,
    status: str = "running",
    execution_id: str = _EXEC_ARN,
    idem: str = "1",
) -> tuple[uuid.UUID, uuid.UUID]:
    with harness_sf() as db:
        if project_id is None:
            proj = Project(owner_user_id=user_id, title="Remote Trip", settings_json={})
            db.add(proj)
            db.flush()
            project_id = proj.id
        job_id = uuid.uuid4()
        db.add(
            RenderJob(
                id=job_id,
                project_id=project_id,
                owner_user_id=user_id,
                idempotency_key=f"idem-{idem}",
                idempotency_hash=f"hash-{idem}",
                spec_json={},
                status=status,
                is_chunked=True,
                render_backend="aws_sfn_lambda",
                external_execution_id=execution_id,
                output_object_key=f"outputs/{job_id}.mp4",
                thumbnail_key=f"outputs/{job_id}.webp",
            )
        )
        db.flush()
        db.add(
            RenderJobChunk(
                render_job_id=job_id,
                chunk_index=0,
                start_frame=0,
                end_frame=100,
                status="succeeded",
                chunk_object_key=f"outputs/chunks/{job_id}/0000.mp4",
            )
        )
        db.commit()
        return project_id, job_id


def _job_keys(job_id: uuid.UUID) -> list[str]:
    return [
        f"outputs/{job_id}.mp4",
        f"outputs/{job_id}.webp",
        f"outputs/manifests/{job_id}.json",
        f"outputs/chunks/{job_id}/0000.mp4",
    ]


def test_delete_project_purges_render_objects_and_cancels_remote_execution(
    api_harness: AppHarness,
) -> None:
    harness = api_harness
    user = harness.create_user("del-proj@example.com", _PASSWORD)
    backend = _FakeRemoteBackend()
    harness.app.state.render_backend = backend
    project_id, job_id = _seed_remote_chunked_job(harness.session_factory, user.id)
    keys = _job_keys(job_id)
    for key in keys:
        harness.store.put_bytes(key, b"x")

    _delete_project(harness, "del-proj@example.com", project_id)

    assert backend.cancelled == [_EXEC_ARN]
    assert backend.cleaned == [job_id]
    for key in keys:
        with pytest.raises(FileNotFoundError):
            harness.store.get_bytes(key)
    if harness.engine.dialect.name == "postgresql":
        assert _row_counts(harness) == (0, 0)


def test_delete_project_skips_cancel_for_finished_remote_job_but_cleans_staging(
    api_harness: AppHarness,
) -> None:
    harness = api_harness
    user = harness.create_user("del-done@example.com", _PASSWORD)
    backend = _FakeRemoteBackend()
    harness.app.state.render_backend = backend
    project_id, job_id = _seed_remote_chunked_job(
        harness.session_factory, user.id, status="succeeded"
    )

    _delete_project(harness, "del-done@example.com", project_id)

    assert backend.cancelled == []
    assert backend.cleaned == [job_id]


def test_delete_project_returns_204_when_cancel_and_store_delete_fail(
    api_harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = api_harness
    user = harness.create_user("del-fail@example.com", _PASSWORD)
    backend = _FakeRemoteBackend(failing_cancels=frozenset({_EXEC_ARN}))
    harness.app.state.render_backend = backend
    project_id, job_id = _seed_remote_chunked_job(harness.session_factory, user.id)
    keys = _job_keys(job_id)
    for key in keys:
        harness.store.put_bytes(key, b"x")
    real_delete = harness.store.delete

    def flaky_delete(key: str) -> None:
        if key == keys[0]:
            raise OSError("store unavailable")
        real_delete(key)

    monkeypatch.setattr(harness.store, "delete", flaky_delete)

    with caplog.at_level("WARNING", logger="trip_api.render_cleanup"):
        _delete_project(harness, "del-fail@example.com", project_id)

    cancel_failures = [r for r in caplog.records if "Failed to cancel" in r.getMessage()]
    assert len(cancel_failures) == 1
    assert _EXEC_ARN in cancel_failures[0].getMessage()
    assert cancel_failures[0].exc_info is not None
    assert backend.cleaned == [job_id]
    for key in keys[1:]:
        with pytest.raises(FileNotFoundError):
            harness.store.get_bytes(key)


def test_delete_account_continues_after_one_cancel_fails(
    api_harness: AppHarness,
) -> None:
    harness = api_harness
    user = harness.create_user("del-acct@example.com", _PASSWORD)
    exec_a = f"{_EXEC_ARN}:a"
    exec_b = f"{_EXEC_ARN}:b"
    backend = _FakeRemoteBackend(failing_cancels=frozenset({exec_a}))
    harness.app.state.render_backend = backend
    project_id, job_a = _seed_remote_chunked_job(
        harness.session_factory, user.id, execution_id=exec_a, idem="a"
    )
    _, job_b = _seed_remote_chunked_job(
        harness.session_factory, user.id, project_id=project_id, execution_id=exec_b, idem="b"
    )
    keys = _job_keys(job_a) + _job_keys(job_b)
    for key in keys:
        harness.store.put_bytes(key, b"x")

    client, csrf = harness.login_client("del-acct@example.com", _PASSWORD)
    try:
        resp = client.request(
            "DELETE",
            "/api/v1/auth/me",
            json={"current_password": _PASSWORD},
            headers={"X-CSRF-Token": csrf},
        )
        assert resp.status_code == 204, resp.text
    finally:
        client.close()

    assert backend.cancelled == [exec_b]
    assert sorted(backend.cleaned) == sorted([job_a, job_b])
    for key in keys:
        with pytest.raises(FileNotFoundError):
            harness.store.get_bytes(key)
