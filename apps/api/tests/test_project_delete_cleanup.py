from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from trip_api.db import Project, RenderJob, RenderJobChunk

if TYPE_CHECKING:
    from conftest import HarnessFactory

_PASSWORD = "correct-horse-battery-staple"
_EXEC_ARN = "arn:aws:states:eu-central-1:000000000000:execution:test:1"


class _FakeRemoteBackend:
    name = "aws_sfn_lambda"
    is_remote = True

    def __init__(self) -> None:
        self.cancelled: list[str] = []
        self.cleaned: list[uuid.UUID] = []

    def cancel(self, execution_ref: str) -> None:
        self.cancelled.append(execution_ref)

    def cleanup_staging(self, job_id: uuid.UUID) -> None:
        self.cleaned.append(job_id)


def _seed_remote_chunked_job(
    harness_sf: sessionmaker[Session], user_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID]:
    with harness_sf() as db:
        proj = Project(owner_user_id=user_id, title="Remote Trip", settings_json={})
        db.add(proj)
        db.flush()
        job_id = uuid.uuid4()
        db.add(
            RenderJob(
                id=job_id,
                project_id=proj.id,
                owner_user_id=user_id,
                idempotency_key="idem-1",
                idempotency_hash="hash-1",
                spec_json={},
                status="running",
                is_chunked=True,
                render_backend="aws_sfn_lambda",
                external_execution_id=_EXEC_ARN,
                output_object_key=f"outputs/{job_id}.mp4",
                thumbnail_key=f"outputs/{job_id}.webp",
            )
        )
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
        return proj.id, job_id


def test_delete_project_purges_render_objects_and_cancels_remote_execution(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness()
    user = harness.create_user("del-proj@example.com", _PASSWORD)
    backend = _FakeRemoteBackend()
    harness.app.state.render_backend = backend
    project_id, job_id = _seed_remote_chunked_job(harness.session_factory, user.id)

    keys = [
        f"outputs/{job_id}.mp4",
        f"outputs/{job_id}.webp",
        f"outputs/manifests/{job_id}.json",
        f"outputs/chunks/{job_id}/0000.mp4",
    ]
    for key in keys:
        harness.store.put_bytes(key, b"x")

    client, csrf = harness.login_client("del-proj@example.com", _PASSWORD)
    try:
        resp = client.delete(f"/api/v1/projects/{project_id}", headers={"X-CSRF-Token": csrf})
        assert resp.status_code == 204, resp.text
    finally:
        client.close()

    assert backend.cancelled == [_EXEC_ARN]
    assert backend.cleaned == [job_id]
    for key in keys:
        with pytest.raises(FileNotFoundError):
            harness.store.get_bytes(key)
    with harness.session_factory() as db:
        assert db.scalars(select(RenderJob)).all() == []
