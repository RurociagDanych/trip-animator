"""A commit whose acknowledgement is lost must never delete the Silver the row points at."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest
import trip_api.ingest as ingest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_silver_replay_dead_letter import (  # noqa: F401
    TARGET,
    _in_process_parser,
    _seed,
    _stage,
)
from trip_api.db import Stage

if TYPE_CHECKING:
    from conftest import AppHarness


def _lost_ack() -> OperationalError:
    return OperationalError("COMMIT", {}, Exception("server closed the connection"))


@pytest.fixture
def break_post_commit_reads(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[bool]]:
    """Make every Stage column read fail once armed, as when the database is unreachable."""
    armed: list[bool] = []
    real_scalar = Session.scalar

    def scalar(self: Session, *args: Any, **kwargs: Any) -> Any:
        if armed:
            raise OperationalError("SELECT", {}, Exception("server closed the connection"))
        return real_scalar(self, *args, **kwargs)

    monkeypatch.setattr(Session, "scalar", scalar)
    yield armed


def _lose_ack_of_silver_swap(
    monkeypatch: pytest.MonkeyPatch,
    stage_id: uuid.UUID,
    old_key: str,
    armed: list[bool] | None = None,
) -> None:
    """Make the first commit that swaps the stage's Silver key land and then raise."""
    real_commit = Session.commit
    tripped = False

    def commit(self: Session) -> None:
        nonlocal tripped
        swaps = any(
            isinstance(obj, Stage) and obj.id == stage_id and obj.silver_object_key != old_key
            for obj in list(self.identity_map.values())
        )
        real_commit(self)
        if swaps and not tripped:
            tripped = True
            if armed is not None:
                armed.append(True)
            raise _lost_ack()

    monkeypatch.setattr(Session, "commit", commit)


def test_replay_with_lost_commit_ack_keeps_the_committed_silver(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    old_key = _stage(harness, sid).silver_object_key
    harness.store.put_bytes(old_key, b"old", content_type="application/vnd.apache.parquet")
    _lose_ack_of_silver_swap(monkeypatch, sid, old_key)

    with harness.session_factory() as db:
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    after = _stage(harness, sid)
    assert result.outcome == "replayed"
    assert after.etl_version == TARGET
    assert after.silver_object_key != old_key
    assert harness.store.exists(after.silver_object_key)
    assert not harness.store.exists(old_key)


def test_replay_with_unreadable_commit_outcome_keeps_both_silver_objects(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    break_post_commit_reads: list[bool],
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    old_key = _stage(harness, sid).silver_object_key
    harness.store.put_bytes(old_key, b"old", content_type="application/vnd.apache.parquet")
    _lose_ack_of_silver_swap(monkeypatch, sid, old_key, break_post_commit_reads)

    with harness.session_factory() as db:
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    break_post_commit_reads.clear()
    after = _stage(harness, sid)
    assert result.outcome == "deferred"
    assert harness.store.exists(old_key)
    assert harness.store.exists(after.silver_object_key)


def _upload_stage(harness: AppHarness, sample_gpx: bytes) -> tuple[Any, str, str, str]:
    harness.create_user("ambiguous@example.test")
    client, csrf = harness.login_client("ambiguous@example.test")
    project_id = client.post(
        "/api/v1/projects", json={"title": "Ambiguous"}, headers={"X-CSRF-Token": csrf}
    ).json()["id"]
    stage_id = client.post(
        f"/api/v1/projects/{project_id}/gpx",
        files={"file": ("a.gpx", sample_gpx, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]
    return client, csrf, project_id, stage_id


def test_trim_with_lost_commit_ack_keeps_the_committed_silver(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, csrf, project_id, stage_id = _upload_stage(harness, sample_gpx)
    old_key = _stage(harness, uuid.UUID(stage_id)).silver_object_key
    _lose_ack_of_silver_swap(monkeypatch, uuid.UUID(stage_id), old_key)

    resp = client.patch(
        f"/api/v1/projects/{project_id}/stages/{stage_id}",
        json={"trim_start_s": 30.0, "trim_end_s": 150.0},
        headers={"X-CSRF-Token": csrf},
    )

    after = _stage(harness, uuid.UUID(stage_id))
    assert resp.status_code == 200, resp.text
    assert after.trim_start_s == 30.0
    assert after.silver_object_key != old_key
    assert harness.store.exists(after.silver_object_key)
    assert not harness.store.exists(old_key)


def test_trim_with_unreadable_commit_outcome_keeps_both_silver_objects(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    break_post_commit_reads: list[bool],
) -> None:
    client, csrf, project_id, stage_id = _upload_stage(harness, sample_gpx)
    old_key = _stage(harness, uuid.UUID(stage_id)).silver_object_key
    _lose_ack_of_silver_swap(monkeypatch, uuid.UUID(stage_id), old_key, break_post_commit_reads)

    with pytest.raises(OperationalError):
        client.patch(
            f"/api/v1/projects/{project_id}/stages/{stage_id}",
            json={"trim_start_s": 30.0, "trim_end_s": 150.0},
            headers={"X-CSRF-Token": csrf},
        )

    break_post_commit_reads.clear()
    after = _stage(harness, uuid.UUID(stage_id))
    assert harness.store.exists(old_key)
    assert harness.store.exists(after.silver_object_key)


def test_split_with_lost_commit_ack_keeps_the_committed_silver(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, csrf, project_id, stage_id = _upload_stage(harness, sample_gpx)
    before = _stage(harness, uuid.UUID(stage_id))
    old_key = before.silver_object_key
    _lose_ack_of_silver_swap(monkeypatch, uuid.UUID(stage_id), old_key)

    resp = client.post(
        f"/api/v1/projects/{project_id}/stages/{stage_id}/split",
        json={"split_distance_m": before.distance_m / 2.0},
        headers={"X-CSRF-Token": csrf},
    )

    assert resp.status_code == 200, resp.text
    part1 = _stage(harness, uuid.UUID(resp.json()["part1"]["id"]))
    part2 = _stage(harness, uuid.UUID(resp.json()["part2"]["id"]))
    assert part1.silver_object_key != old_key
    assert harness.store.exists(part1.silver_object_key)
    assert harness.store.exists(part2.silver_object_key)
    assert not harness.store.exists(old_key)


def test_stage_delete_sweeps_the_silver_prefix_only_after_commit(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    events: list[str] = []
    real_iter = harness.store.iter_objects

    def iter_objects(prefix: str) -> Any:
        events.append("sweep")
        return real_iter(prefix)

    monkeypatch.setattr(harness.store, "iter_objects", iter_objects)
    with harness.session_factory() as db:
        row = db.get(Stage, sid)
        assert row is not None
        real_commit = db.commit

        def commit() -> None:
            events.append("commit")
            real_commit()

        monkeypatch.setattr(db, "commit", commit)
        ingest._delete_stage_and_artifacts(db, harness.store, row)
        db.commit()

    assert events.index("commit") < events.index("sweep")
