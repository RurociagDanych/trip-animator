from __future__ import annotations

import errno
import getpass
import gzip
import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import trip_api.ingest as ingest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from botocore.exceptions import ClientError, EndpointConnectionError
from sqlalchemy import inspect, select
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError
from trip_api.cli import main as cli_main
from trip_api.cli import run_replay_silver
from trip_api.db import AuditEvent, Project, Stage, create_db_engine
from trip_api.deps import ensure_utc
from trip_api.ingest import (
    SILVER_REPLAY_DEFERRAL_WARNING_THRESHOLD,
    SILVER_REPLAY_EXECUTION_TIMEOUT,
    SILVER_REPLAY_LEASE,
    SILVER_REPLAY_MAX_ATTEMPTS,
    is_infrastructure_error,
    replay_outdated_silver_stages,
    select_silver_replay_candidate_ids,
    silver_replay_backoff,
)
from trip_api.services import (
    stage_chart_cache_key,
    stage_events_cache_key,
    stage_lod_cache_key,
)
from trip_telemetry import TrackParseError, parse_track_bytes

if TYPE_CHECKING:
    from conftest import AppHarness

TARGET = 50
_REAL_PARSER = ingest.parse_track_with_timeout


@pytest.fixture(autouse=True)
def _in_process_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    # The isolated parser spawns a process per stage and would dominate the runtime.

    def parse(raw: bytes, **kwargs: object) -> object:
        kwargs.pop("filename", None)
        return parse_track_bytes(raw, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest, "parse_track_with_timeout", parse)


_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _seed(
    h: AppHarness,
    *,
    poisoned: int,
    valid: int,
    gpx: bytes,
    trim_end_s: float | None = None,
    warnings: list[dict[str, object]] | None = None,
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    # Poisoned stages come first (oldest) so they sit at the head of the queue.
    user = h.create_user("replay@example.test")
    bad_ids: list[uuid.UUID] = []
    good_ids: list[uuid.UUID] = []
    with h.session_factory() as db:
        project = Project(owner_user_id=user.id, title="replay")
        db.add(project)
        db.flush()
        for i in range(poisoned + valid):
            is_bad = i < poisoned
            sid = uuid.uuid4()
            bronze_key = f"bronze/{sid}.gpx"
            h.store.put_bytes(
                bronze_key, b"not a track" if is_bad else gpx, content_type="application/gpx+xml"
            )
            db.add(
                Stage(
                    id=sid,
                    project_id=project.id,
                    source_type="gpx",
                    source_format="gpx",
                    name=f"stage {i}",
                    stage_order=i,
                    bronze_object_key=bronze_key,
                    silver_object_key=f"silver/{sid}.parquet",
                    etl_version=0,
                    bronze_sha256="x" * 64,
                    point_count=0,
                    distance_m=0.0,
                    trim_end_s=trim_end_s,
                    warnings_json=warnings or [],
                    created_at=_EPOCH + timedelta(seconds=i),
                )
            )
            (bad_ids if is_bad else good_ids).append(sid)
        db.commit()
    return bad_ids, good_ids


def _stage(h: AppHarness, stage_id: uuid.UUID) -> Stage:
    with h.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        db.expunge(stage)
        return stage


def _dead_letter_events(h: AppHarness) -> list[AuditEvent]:
    with h.session_factory() as db:
        return list(
            db.scalars(
                select(AuditEvent).where(
                    AuditEvent.event_type == "platform.silver_replay_dead_lettered"
                )
            ).all()
        )


def test_poisoned_head_of_queue_does_not_starve_valid_stages(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    bad_ids, good_ids = _seed(harness, poisoned=60, valid=5, gpx=sample_gpx)

    # 60 poisoned stages burn 3 attempts each at 50 per batch, so valid stages start progressing
    # in run 4 instead of never.
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS + 1):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    assert all(_stage(harness, sid).etl_version == TARGET for sid in good_ids)

    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    for sid in bad_ids:
        stage = _stage(harness, sid)
        assert stage.silver_replay_attempts == SILVER_REPLAY_MAX_ATTEMPTS
        assert stage.silver_replay_dead_lettered_at is not None
    assert len(_dead_letter_events(harness)) == 60


def test_dead_letter_after_max_attempts_is_audited_and_excluded(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)

    for attempt in range(1, SILVER_REPLAY_MAX_ATTEMPTS + 1):
        with harness.session_factory() as db:
            stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
        assert stats["failed_count"] == 1
        stage = _stage(harness, bad)
        assert stage.silver_replay_attempts == attempt
        assert stage.silver_replay_last_error
        assert (stage.silver_replay_dead_lettered_at is not None) == (
            attempt == SILVER_REPLAY_MAX_ATTEMPTS
        )

    events = _dead_letter_events(harness)
    assert len(events) == 1
    assert events[0].metadata_json["stage_id"] == str(bad)
    assert events[0].metadata_json["error_class"]

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
        dry = replay_outdated_silver_stages(
            db, harness.store, target_etl_version=TARGET, dry_run=True
        )
    assert stats["candidate_count"] == 0
    assert dry["candidate_count"] == 0
    assert _stage(harness, bad).silver_replay_attempts == SILVER_REPLAY_MAX_ATTEMPTS


def test_success_clears_failure_state(harness: AppHarness, sample_gpx: bytes) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    with harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    assert _stage(harness, bad).silver_replay_attempts == 1

    harness.store.put_bytes(
        _stage(harness, bad).bronze_object_key, sample_gpx, content_type="application/gpx+xml"
    )
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    assert stats["replayed_count"] == 1
    stage = _stage(harness, bad)
    assert stage.etl_version == TARGET
    assert stage.silver_replay_attempts == 0
    assert stage.silver_replay_last_error is None
    assert stage.silver_replay_dead_lettered_at is None


def test_new_etl_version_retries_dead_lettered_stage_once_more(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    assert _stage(harness, bad).silver_replay_dead_lettered_at is not None

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET + 1)
    assert stats["candidate_count"] == 1
    assert stats["failed_count"] == 1
    stage = _stage(harness, bad)
    assert stage.silver_replay_attempts == 1
    assert stage.silver_replay_dead_lettered_at is None

    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS - 1):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET + 1)
    assert _stage(harness, bad).silver_replay_dead_lettered_at is not None
    assert len(_dead_letter_events(harness)) == 2


def test_each_stage_is_committed_before_the_next_one_runs(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, good_ids = _seed(harness, poisoned=0, valid=3, gpx=sample_gpx)
    failing_stage = _stage(harness, good_ids[2])
    failing_prefix = f"silver/{failing_stage.project_id}/{failing_stage.id}_"
    real_put = harness.store.put_bytes

    def flaky_put(key: str, data: bytes, **kwargs: object) -> None:
        if key.startswith(failing_prefix) and key.endswith(".parquet"):
            raise ValueError("object rejected")
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(harness.store, "put_bytes", flaky_put)
        with harness.session_factory() as db:
            stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 2
    assert stats["failed_count"] == 1
    assert _stage(harness, good_ids[0]).etl_version == TARGET
    assert _stage(harness, good_ids[1]).etl_version == TARGET
    failed = _stage(harness, good_ids[2])
    assert failed.etl_version == 0
    assert failed.silver_replay_attempts == 1
    assert "ValueError" in (failed.silver_replay_last_error or "")


def test_partial_write_never_leaves_silver_ahead_of_the_database(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    silver_key = _stage(harness, sid).silver_object_key
    harness.store.put_bytes(silver_key, b"OLD-SILVER", content_type="application/octet-stream")

    def failing_chart(*args: object, **kwargs: object) -> bytes:
        raise ValueError("deterministic chart failure")

    monkeypatch.setattr(ingest, "build_stage_chart_cache_bytes", failing_chart)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, sid)
    assert stage.silver_replay_dead_lettered_at is not None
    assert stage.etl_version == 0
    assert harness.store.get_bytes(silver_key) == b"OLD-SILVER"


def test_dag_and_cli_replay_produce_identical_results(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    split = [{"code": "vault_canonical_excluded_split_segment"}]
    _, (dag_id, cli_id) = _seed(
        harness, poisoned=0, valid=2, gpx=sample_gpx, trim_end_s=90, warnings=split
    )

    with harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET, batch_size=1)
    assert _stage(harness, dag_id).etl_version == TARGET
    assert _stage(harness, cli_id).etl_version == 0
    run_replay_silver(
        harness.settings,
        stage_id=cli_id,
        target_etl_version=TARGET,
        database_url=harness.settings.database_url,
    )

    dag, cli = _stage(harness, dag_id), _stage(harness, cli_id)
    for column in (
        "etl_version",
        "bronze_sha256",
        "point_count",
        "distance_m",
        "elevation_gain_m",
        "moving_seconds",
        "elapsed_seconds",
        "has_timestamps",
        "min_lat",
        "max_lat",
        "min_lon",
        "max_lon",
        "warnings_json",
        "source_format",
    ):
        assert getattr(dag, column) == getattr(cli, column), column
    assert split[0] in cli.warnings_json
    for key_of in (stage_lod_cache_key, stage_chart_cache_key):
        dag_raw = harness.store.get_bytes(key_of(dag.project_id, dag.id))
        cli_raw = harness.store.get_bytes(key_of(cli.project_id, cli.id))
        dag_cache = json.loads(gzip.decompress(dag_raw))
        cli_cache = json.loads(gzip.decompress(cli_raw))
        assert dag_cache.pop("silver_object_key") == dag.silver_object_key
        assert cli_cache.pop("silver_object_key") == cli.silver_object_key
        assert dag_cache == cli_cache


def test_stages_before_a_hard_crash_stay_committed(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, good_ids = _seed(harness, poisoned=0, valid=3, gpx=sample_gpx)
    crashing_stage = _stage(harness, good_ids[2])
    crashing_prefix = f"silver/{crashing_stage.project_id}/{crashing_stage.id}_"
    real_put = harness.store.put_bytes
    seen_by_other_session: list[int] = []

    def crashing_put(key: str, data: bytes, **kwargs: object) -> None:
        if key.startswith(crashing_prefix) and key.endswith(".parquet"):
            seen_by_other_session.extend(_stage(harness, sid).etl_version for sid in good_ids[:2])
            raise KeyboardInterrupt
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(harness.store, "put_bytes", crashing_put)
    with pytest.raises(KeyboardInterrupt), harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert seen_by_other_session == [TARGET, TARGET]
    assert _stage(harness, good_ids[2]).etl_version == 0


def test_cli_replay_uses_same_attempt_accounting(harness: AppHarness, sample_gpx: bytes) -> None:
    bad_ids, good_ids = _seed(harness, poisoned=1, valid=1, gpx=sample_gpx)

    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        report = run_replay_silver(
            harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
        )

    assert _stage(harness, good_ids[0]).etl_version == TARGET
    stage = _stage(harness, bad_ids[0])
    assert stage.silver_replay_attempts == SILVER_REPLAY_MAX_ATTEMPTS
    assert stage.silver_replay_dead_lettered_at is not None

    report = run_replay_silver(
        harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
    )
    assert report.matched_stages == 0


def test_cli_replay_skips_stage_already_at_target_version(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (first, second) = _seed(harness, poisoned=0, valid=2, gpx=sample_gpx)
    real_get = harness.store.get_bytes
    calls: list[str] = []

    def get_and_finish_second(key: str, *args: object, **kwargs: object) -> bytes:
        calls.append(key)
        if len(calls) == 1:
            with harness.session_factory() as other:
                other_stage = other.get(Stage, second)
                assert other_stage is not None
                other_stage.etl_version = TARGET
                other.commit()
        return real_get(key, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(harness.store, "get_bytes", get_and_finish_second)
    monkeypatch.setattr("trip_api.cli.build_object_store", lambda _cfg: harness.store)
    report = run_replay_silver(
        harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
    )

    assert report.replayed_stages == 1
    assert len(calls) == 1
    assert _stage(harness, first).etl_version == TARGET


def test_cli_replay_selects_stage_without_bronze_hash(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    with harness.session_factory() as db:
        stage = db.get(Stage, sid)
        assert stage is not None
        stage.etl_version = TARGET
        stage.bronze_sha256 = None
        db.commit()

    report = run_replay_silver(
        harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
    )

    assert report.replayed_stages == 1
    assert _stage(harness, sid).bronze_sha256 is not None


def test_cli_replay_survives_stage_deleted_after_listing(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    (bad,), (doomed, last) = _seed(harness, poisoned=1, valid=2, gpx=sample_gpx)
    real_get = harness.store.get_bytes

    def get_and_delete_doomed(key: str, *args: object, **kwargs: object) -> bytes:
        with harness.session_factory() as other:
            row = other.get(Stage, doomed)
            if row is not None:
                other.delete(row)
                other.commit()
        return real_get(key, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(harness.store, "get_bytes", get_and_delete_doomed)
    monkeypatch.setattr("trip_api.cli.build_object_store", lambda _cfg: harness.store)
    report = run_replay_silver(
        harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
    )

    assert report.failed_stages == 1
    assert report.replayed_stages == 1
    assert _stage(harness, last).etl_version == TARGET
    assert _stage(harness, bad).silver_replay_attempts == 1


def test_cli_replay_reports_and_audits_dead_lettered_stages(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    reports = [
        run_replay_silver(
            harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
        )
        for _ in range(SILVER_REPLAY_MAX_ATTEMPTS)
    ]

    assert [r.dead_lettered_stages for r in reports] == [0, 0, 1]
    with harness.session_factory() as db:
        summaries = db.scalars(
            select(AuditEvent).where(AuditEvent.event_type == "platform.silver_replayed")
        ).all()
    assert len(summaries) == 1
    assert summaries[0].metadata_json["dead_lettered_count"] == 1


def test_lower_target_does_not_lower_the_recorded_failure_version(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    with harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET + 1)
    with harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, bad)
    assert stage.silver_replay_failed_etl_version == TARGET + 1
    assert stage.silver_replay_attempts == 2


def test_dead_letter_at_a_newer_target_is_not_selected_for_a_lower_one(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET + 1)

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, bad)
    assert stats["candidate_count"] == 0
    assert stage.silver_replay_failed_etl_version == TARGET + 1
    assert stage.silver_replay_attempts == SILVER_REPLAY_MAX_ATTEMPTS


def test_error_while_applying_the_result_is_counted_without_partial_row_state(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    real_apply = ingest._apply_stage_artifacts

    def half_apply(stage: Stage, artifacts: object, *, target_etl_version: int) -> None:
        real_apply(stage, artifacts, target_etl_version=target_etl_version)  # type: ignore[arg-type]
        raise ValueError("boom after mutating the row")

    monkeypatch.setattr(ingest, "_apply_stage_artifacts", half_apply)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, sid)
    assert stats["failed_count"] == 1
    assert stage.etl_version == 0
    assert stage.point_count == 0
    assert stage.silver_replay_attempts == 1


def test_database_outage_while_applying_the_result_is_deferred_not_counted(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def flush_fails(stage: Stage, artifacts: object, *, target_etl_version: int) -> None:
        raise OperationalError("UPDATE stages", {}, Exception("server closed the connection"))

    monkeypatch.setattr(ingest, "_apply_stage_artifacts", flush_fails)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, sid)
    assert stats["deferred_count"] == 1
    assert stats["failed_count"] == 0
    assert stage.silver_replay_attempts == 0
    assert stage.silver_replay_next_attempt_at is not None


def _deadlock() -> OperationalError:
    return OperationalError("SELECT stages", {}, Exception("deadlock detected"))


def test_deadlock_while_leasing_defers_the_stage_instead_of_failing_the_run(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, good_ids = _seed(harness, poisoned=0, valid=2, gpx=sample_gpx)

    def lease_deadlocks(*args: object, **kwargs: object) -> object:
        raise _deadlock()

    monkeypatch.setattr(ingest, "_acquire_lease", lease_deadlocks)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["deferred_count"] == 1
    assert stats["failed_count"] == 0
    assert all(_stage(harness, sid).silver_replay_attempts == 0 for sid in good_ids)


def test_deadlock_while_recording_a_failure_defers_instead_of_failing_the_run(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=1, gpx=sample_gpx)

    def lock_deadlocks(*args: object, **kwargs: object) -> object:
        raise _deadlock()

    monkeypatch.setattr(ingest, "_lock_stage", lock_deadlocks)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["deferred_count"] == 1
    assert stats["dead_lettered_count"] == 0
    assert _stage(harness, bad).silver_replay_dead_lettered_at is None


def _break_object_store(
    monkeypatch: pytest.MonkeyPatch, harness: AppHarness, calls: list[str] | None = None
) -> None:
    def down(key: str, *args: object, **kwargs: object) -> bytes:
        if calls is not None:
            calls.append(key)
        raise ConnectionError("endpoint unreachable")

    monkeypatch.setattr(harness.store, "get_bytes", down)


def test_object_store_outage_does_not_dead_letter_healthy_stages(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    with pytest.MonkeyPatch.context() as mp:
        _break_object_store(mp, harness)
        for _ in range(SILVER_REPLAY_MAX_ATTEMPTS + 1):
            with harness.session_factory() as db:
                replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
                # Backoff keeps the stage out of the next selection until the retry time.
                dry = replay_outdated_silver_stages(
                    db, harness.store, target_etl_version=TARGET, dry_run=True
                )
            assert dry["candidate_count"] == 0

    stage = _stage(harness, sid)
    assert stage.silver_replay_dead_lettered_at is None
    assert stage.silver_replay_attempts == 0
    assert stage.silver_replay_next_attempt_at is not None
    assert ensure_utc(stage.silver_replay_next_attempt_at) > datetime.now(UTC)

    with harness.session_factory() as db:
        row = db.get(Stage, sid)
        assert row is not None
        row.silver_replay_next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    assert stats["replayed_count"] == 1
    recovered = _stage(harness, sid)
    assert recovered.etl_version == TARGET
    assert recovered.silver_replay_next_attempt_at is None


def test_outage_stops_the_run_after_the_first_infrastructure_failure(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, good_ids = _seed(harness, poisoned=0, valid=3, gpx=sample_gpx)
    calls: list[str] = []
    _break_object_store(monkeypatch, harness, calls)

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert len(calls) == 1
    assert stats["deferred_count"] == 1
    assert stats["failed_count"] == 0
    untouched = [_stage(harness, sid) for sid in good_ids[1:]]
    assert all(s.silver_replay_next_attempt_at is None for s in untouched)


def test_lease_outlasts_the_dag_execution_timeout_by_a_margin() -> None:
    assert SILVER_REPLAY_LEASE == SILVER_REPLAY_EXECUTION_TIMEOUT + timedelta(minutes=5)


def test_stages_that_keep_being_deferred_do_not_block_the_head_of_the_queue(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, (stuck, fresh) = _seed(harness, poisoned=0, valid=2, gpx=sample_gpx)
    with harness.session_factory() as db:
        row = db.get(Stage, stuck)
        assert row is not None
        row.silver_replay_deferrals = 4
        row.silver_replay_next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()

    with harness.session_factory() as db:
        ordered = select_silver_replay_candidate_ids(db, TARGET)
        first_batch = select_silver_replay_candidate_ids(db, TARGET, limit=1)

    assert ordered == [fresh, stuck]
    assert first_batch == [fresh]


def test_backoff_doubles_from_five_minutes_up_to_six_hours() -> None:
    delays = [silver_replay_backoff(n) for n in range(1, 12)]
    assert delays[0] == timedelta(minutes=5)
    assert delays[1] == timedelta(minutes=10)
    assert delays[2] == timedelta(minutes=20)
    assert max(delays) == timedelta(hours=6)
    assert delays[-1] == timedelta(hours=6)


@pytest.mark.parametrize(
    ("exc", "infrastructure"),
    [
        (ConnectionError("down"), True),
        (TimeoutError("slow"), True),
        (PermissionError("denied"), True),
        (ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject"), True),
        (EndpointConnectionError(endpoint_url="http://s3.invalid"), True),
        (OperationalError("SELECT 1", {}, Exception("server closed the connection")), True),
        (InterfaceError("SELECT 1", {}, Exception("connection already closed")), True),
        (DBAPIError("SELECT 1", {}, Exception("gone"), connection_invalidated=True), True),
        (DBAPIError("SELECT 1", {}, Exception("bad statement")), False),
        (IntegrityError("INSERT", {}, Exception("duplicate key")), False),
        (FileNotFoundError("missing bronze"), False),
        (ValueError("bad payload"), False),
        (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), False),
        (KeyError("x"), False),
    ],
)
def test_infrastructure_errors_are_told_apart_from_data_errors(
    exc: BaseException, infrastructure: bool
) -> None:
    assert is_infrastructure_error(exc) is infrastructure


def test_missing_bronze_object_counts_toward_the_dead_letter(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    harness.store.delete(_stage(harness, sid).bronze_object_key)

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["failed_count"] == 1
    assert _stage(harness, sid).silver_replay_attempts == 1


def test_include_dead_lettered_clears_and_replays_the_stage(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    harness.store.put_bytes(
        _stage(harness, bad).bronze_object_key, sample_gpx, content_type="application/gpx+xml"
    )

    skipped = run_replay_silver(
        harness.settings, target_etl_version=TARGET, database_url=harness.settings.database_url
    )
    assert skipped.replayed_stages == 0
    assert skipped.skipped_dead_lettered == 1

    report = run_replay_silver(
        harness.settings,
        target_etl_version=TARGET,
        include_dead_lettered=True,
        database_url=harness.settings.database_url,
    )

    assert report.replayed_stages == 1
    stage = _stage(harness, bad)
    assert stage.etl_version == TARGET
    assert stage.silver_replay_attempts == 0
    assert stage.silver_replay_dead_lettered_at is None


def test_cli_stage_id_reports_a_dead_lettered_stage_instead_of_skipping_silently(
    harness: AppHarness,
    sample_gpx: bytes,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
    monkeypatch.setattr("trip_api.cli.build_object_store", lambda _cfg: harness.store)

    code = cli_main(
        [
            "replay-silver",
            "--stage-id",
            str(bad),
            "--target-etl-version",
            str(TARGET),
            "--database-url",
            harness.settings.database_url,
        ]
    )

    assert code == 1
    assert "dead-lettered" in capsys.readouterr().err


def _clear_backoff(h: AppHarness, stage_ids: list[uuid.UUID]) -> None:
    with h.session_factory() as db:
        for sid in stage_ids:
            row = db.get(Stage, sid)
            assert row is not None
            row.silver_replay_next_attempt_at = None
        db.commit()


def _dead_letter_all(harness: AppHarness) -> None:
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)


def _restore_bronze(harness: AppHarness, stage_ids: list[uuid.UUID], gpx: bytes) -> None:
    for sid in stage_ids:
        harness.store.put_bytes(
            _stage(harness, sid).bronze_object_key, gpx, content_type="application/gpx+xml"
        )


def _run_cli(harness: AppHarness, monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    monkeypatch.setattr("trip_api.cli.build_object_store", lambda _cfg: harness.store)
    return cli_main(
        [
            "replay-silver",
            *args,
            "--target-etl-version",
            str(TARGET),
            "--database-url",
            harness.settings.database_url,
        ]
    )


def test_cli_stage_id_reports_a_stage_waiting_in_backoff(
    harness: AppHarness,
    sample_gpx: bytes,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    with harness.session_factory() as db:
        row = db.get(Stage, sid)
        assert row is not None
        row.silver_replay_next_attempt_at = datetime.now(UTC) + timedelta(hours=1)
        db.commit()

    code = _run_cli(harness, monkeypatch, "--stage-id", str(sid))

    assert code == 1
    assert "backoff" in capsys.readouterr().err


def test_cli_stage_id_reports_a_stage_leased_by_a_running_replay(
    harness: AppHarness,
    sample_gpx: bytes,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    with harness.session_factory() as db:
        row = db.get(Stage, sid)
        assert row is not None
        row.silver_replay_leased_until = datetime.now(UTC) + timedelta(minutes=20)
        db.commit()

    code = _run_cli(harness, monkeypatch, "--stage-id", str(sid))

    assert code == 1
    assert "leased" in capsys.readouterr().err


def test_include_dead_lettered_also_overrides_a_backoff(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    with harness.session_factory() as db:
        row = db.get(Stage, sid)
        assert row is not None
        row.silver_replay_next_attempt_at = datetime.now(UTC) + timedelta(hours=1)
        row.silver_replay_deferrals = 3
        db.commit()

    report = run_replay_silver(
        harness.settings,
        target_etl_version=TARGET,
        include_dead_lettered=True,
        database_url=harness.settings.database_url,
    )

    assert report.replayed_stages == 1
    stage = _stage(harness, sid)
    assert stage.silver_replay_next_attempt_at is None
    assert stage.silver_replay_deferrals == 0


def test_dry_run_with_include_dead_lettered_counts_them_and_changes_nothing(
    harness: AppHarness,
    sample_gpx: bytes,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (bad,), _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    _dead_letter_all(harness)

    code = _run_cli(harness, monkeypatch, "--dry-run", "--include-dead-lettered", "--json")

    captured = capsys.readouterr()
    assert code == 0
    assert '"matched_stages": 1' in captured.out
    assert "rerun with" not in captured.err
    assert _stage(harness, bad).silver_replay_dead_lettered_at is not None


def test_include_dead_lettered_clears_only_the_stages_it_actually_leased(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_ids, _ = _seed(harness, poisoned=2, valid=0, gpx=sample_gpx)
    _dead_letter_all(harness)
    first, second = bad_ids
    _restore_bronze(harness, bad_ids, sample_gpx)
    _break_object_store(monkeypatch, harness)
    monkeypatch.setattr("trip_api.cli.build_object_store", lambda _cfg: harness.store)

    report = run_replay_silver(
        harness.settings,
        target_etl_version=TARGET,
        include_dead_lettered=True,
        database_url=harness.settings.database_url,
    )

    assert report.deferred_stages == 1
    assert _stage(harness, first).silver_replay_dead_lettered_at is None
    assert _stage(harness, second).silver_replay_dead_lettered_at is not None
    assert _stage(harness, second).silver_replay_attempts == SILVER_REPLAY_MAX_ATTEMPTS


def _cleared_events(h: AppHarness) -> list[AuditEvent]:
    with h.session_factory() as db:
        return list(
            db.scalars(
                select(AuditEvent).where(
                    AuditEvent.event_type == "platform.silver_replay_dead_letter_cleared"
                )
            ).all()
        )


def test_clearing_a_dead_letter_is_audited_with_the_operator_identity(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_ids, _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    _dead_letter_all(harness)
    _restore_bronze(harness, bad_ids, sample_gpx)

    code = _run_cli(harness, monkeypatch, "--include-dead-lettered", "--actor", "ticket-42")

    assert code == 0
    (event,) = _cleared_events(harness)
    assert event.metadata_json["stage_id"] == str(bad_ids[0])
    assert event.metadata_json["actor"] == "ticket-42"
    assert event.metadata_json["os_user"] == getpass.getuser()


def test_clearing_without_an_actor_still_records_the_os_user(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    bad_ids, _ = _seed(harness, poisoned=1, valid=0, gpx=sample_gpx)
    _dead_letter_all(harness)
    _restore_bronze(harness, bad_ids, sample_gpx)

    run_replay_silver(
        harness.settings,
        target_etl_version=TARGET,
        include_dead_lettered=True,
        database_url=harness.settings.database_url,
    )

    (event,) = _cleared_events(harness)
    assert event.metadata_json["actor"] is None
    assert event.metadata_json["os_user"] == getpass.getuser()


def test_include_dead_lettered_replays_a_crash_looped_stage_and_audits_the_clear(
    harness: AppHarness, sample_gpx: bytes
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    with harness.session_factory() as db:
        row = db.get(Stage, sid)
        assert row is not None
        row.silver_replay_attempts = SILVER_REPLAY_MAX_ATTEMPTS
        row.silver_replay_failed_etl_version = TARGET
        db.commit()

    report = run_replay_silver(
        harness.settings,
        target_etl_version=TARGET,
        include_dead_lettered=True,
        database_url=harness.settings.database_url,
    )

    assert report.replayed_stages == 1
    stage = _stage(harness, sid)
    assert stage.etl_version == TARGET
    assert stage.silver_replay_attempts == 0
    assert len(_cleared_events(harness)) == 1
    assert _dead_letter_events(harness) == []


def _expire_lease(h: AppHarness, stage_id: uuid.UUID) -> None:
    with h.session_factory() as db:
        row = db.get(Stage, stage_id)
        assert row is not None
        row.silver_replay_leased_until = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()


def test_crashing_stage_is_dead_lettered_without_running_it_again(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    calls: list[str] = []

    def crash(raw: bytes, **kwargs: object) -> object:
        calls.append("parse")
        raise KeyboardInterrupt

    monkeypatch.setattr(ingest, "parse_track_with_timeout", crash)
    for attempt in range(1, SILVER_REPLAY_MAX_ATTEMPTS + 1):
        with pytest.raises(KeyboardInterrupt), harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
        assert _stage(harness, sid).silver_replay_attempts == attempt
        with harness.session_factory() as db:
            held = replay_outdated_silver_stages(
                db, harness.store, target_etl_version=TARGET, dry_run=True
            )
        assert held["candidate_count"] == 0
        _expire_lease(harness, sid)

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert len(calls) == SILVER_REPLAY_MAX_ATTEMPTS
    assert stats["dead_lettered_count"] == 1
    stage = _stage(harness, sid)
    assert stage.silver_replay_dead_lettered_at is not None
    assert stage.silver_replay_leased_until is None
    assert len(_dead_letter_events(harness)) == 1


def test_active_lease_keeps_a_second_runner_away(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    inner: list[dict[str, int]] = []
    parses: list[str] = []

    def parse_while_second_runner_looks(raw: bytes, **kwargs: object) -> object:
        parses.append("parse")
        with harness.session_factory() as other:
            inner.append(
                replay_outdated_silver_stages(other, harness.store, target_etl_version=TARGET)
            )
        kwargs.pop("filename", None)
        return parse_track_bytes(raw, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest, "parse_track_with_timeout", parse_while_second_runner_looks)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 1
    assert inner[0]["candidate_count"] == 0
    assert parses == ["parse"]
    stage = _stage(harness, sid)
    assert stage.silver_replay_attempts == 0
    assert stage.silver_replay_leased_until is None


def test_runner_that_lost_its_lease_does_not_apply_its_result(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def parse_after_lease_was_taken_over(raw: bytes, **kwargs: object) -> object:
        with harness.session_factory() as other:
            row = other.get(Stage, sid)
            assert row is not None
            row.silver_replay_leased_until = datetime.now(UTC) + timedelta(hours=2)
            other.commit()
        kwargs.pop("filename", None)
        return parse_track_bytes(raw, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest, "parse_track_with_timeout", parse_after_lease_was_taken_over)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 0
    assert _stage(harness, sid).etl_version == 0
    assert not harness.store.exists(_stage(harness, sid).silver_object_key)


def _replay_object_keys(stage: Stage) -> list[str]:
    return [
        stage.silver_object_key,
        stage_chart_cache_key(stage.project_id, stage.id),
        stage_lod_cache_key(stage.project_id, stage.id),
        stage_events_cache_key(stage.project_id, stage.id),
    ]


def test_stage_deleted_while_building_gets_no_objects_written(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    stage = _stage(harness, sid)
    real_build = ingest._build_stage_artifacts

    def build_then_user_deletes(stage_row: Stage, raw: bytes, *, target_etl_version: int) -> object:
        built = real_build(stage_row, raw, target_etl_version=target_etl_version)
        with harness.session_factory() as other:
            row = other.get(Stage, sid)
            assert row is not None
            ingest._delete_stage_and_artifacts(other, harness.store, row)
            other.commit()
        return built

    monkeypatch.setattr(ingest, "_build_stage_artifacts", build_then_user_deletes)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 0
    assert [k for k in _replay_object_keys(stage) if harness.store.exists(k)] == []
    assert list(harness.store.iter_objects(f"silver/{stage.project_id}/{stage.id}")) == []


def test_stage_trimmed_while_building_is_not_written_and_stays_eligible(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    stage = _stage(harness, sid)
    real_build = ingest._build_stage_artifacts

    def build_then_user_trims(stage_row: Stage, raw: bytes, *, target_etl_version: int) -> object:
        built = real_build(stage_row, raw, target_etl_version=target_etl_version)
        with harness.session_factory() as other:
            row = other.get(Stage, sid)
            assert row is not None
            row.trim_end_s = 5.0
            other.commit()
        return built

    monkeypatch.setattr(ingest, "_build_stage_artifacts", build_then_user_trims)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 0
    assert stats["deferred_count"] == 0
    assert [k for k in _replay_object_keys(stage) if harness.store.exists(k)] == []
    after = _stage(harness, sid)
    assert after.etl_version == 0
    assert after.silver_replay_attempts == 0
    assert after.silver_replay_deferrals == 0
    assert after.silver_replay_leased_until is None
    with harness.session_factory() as db:
        assert select_silver_replay_candidate_ids(db, TARGET) == [sid]


def test_stage_deleted_while_writing_has_its_objects_removed(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    stage = _stage(harness, sid)
    real_put = harness.store.put_bytes
    deleted: list[bool] = []

    def put_and_delete_after_silver(key: str, *args: object, **kwargs: object) -> None:
        real_put(key, *args, **kwargs)  # type: ignore[arg-type]
        if not deleted:
            deleted.append(True)
            with harness.session_factory() as other:
                row = other.get(Stage, sid)
                assert row is not None
                ingest._delete_stage_and_artifacts(other, harness.store, row)
                other.commit()

    monkeypatch.setattr(harness.store, "put_bytes", put_and_delete_after_silver)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 0
    assert [k for k in _replay_object_keys(stage) if harness.store.exists(k)] == []
    assert list(harness.store.iter_objects(f"silver/{stage.project_id}/{stage.id}")) == []


def test_deferral_does_not_touch_a_stage_whose_lease_was_taken_over(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    other_until = datetime.now(UTC) + timedelta(minutes=30)

    def get_after_takeover(key: str, *args: object, **kwargs: object) -> bytes:
        with harness.session_factory() as other:
            row = other.get(Stage, sid)
            assert row is not None
            row.silver_replay_leased_until = other_until
            row.silver_replay_attempts = 2
            other.commit()
        raise ConnectionError("store blip")

    monkeypatch.setattr(harness.store, "get_bytes", get_after_takeover)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["deferred_count"] == 0
    stage = _stage(harness, sid)
    assert stage.silver_replay_attempts == 2
    assert stage.silver_replay_leased_until is not None
    assert ensure_utc(stage.silver_replay_leased_until) == other_until
    assert stage.silver_replay_next_attempt_at is None
    assert stage.silver_replay_deferrals == 0


def test_deferral_does_not_overwrite_a_dead_lettered_stage(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def get_after_dead_letter(key: str, *args: object, **kwargs: object) -> bytes:
        with harness.session_factory() as other:
            row = other.get(Stage, sid)
            assert row is not None
            row.silver_replay_dead_lettered_at = datetime.now(UTC)
            row.silver_replay_attempts = SILVER_REPLAY_MAX_ATTEMPTS
            row.silver_replay_last_error = "ValueError: original cause"
            row.silver_replay_failed_etl_version = TARGET
            row.silver_replay_leased_until = None
            other.commit()
        raise ConnectionError("store blip")

    monkeypatch.setattr(harness.store, "get_bytes", get_after_dead_letter)
    with harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, sid)
    assert stage.silver_replay_last_error == "ValueError: original cause"
    assert stage.silver_replay_attempts == SILVER_REPLAY_MAX_ATTEMPTS
    assert stage.silver_replay_next_attempt_at is None


def test_endlessly_deferred_stage_is_logged_as_a_warning(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def out_of_memory(raw: bytes, **kwargs: object) -> object:
        raise MemoryError

    monkeypatch.setattr(ingest, "parse_track_with_timeout", out_of_memory)

    def defer_once() -> None:
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
        _clear_backoff(harness, [sid])

    with harness.session_factory() as db:
        db.get(Stage, sid).silver_replay_deferrals = (  # type: ignore[union-attr]
            SILVER_REPLAY_DEFERRAL_WARNING_THRESHOLD - 2
        )
        db.commit()
    with caplog.at_level("WARNING", logger="trip_api.ingest"):
        defer_once()
        assert not [r for r in caplog.records if "deferred" in r.getMessage()]
        defer_once()

    (record,) = [r for r in caplog.records if "deferred" in r.getMessage()]
    assert str(sid) in record.getMessage()
    assert str(SILVER_REPLAY_DEFERRAL_WARNING_THRESHOLD) in record.getMessage()


@pytest.mark.parametrize(
    "failure",
    [OSError(errno.ENOSPC, "No space left on device"), MemoryError()],
    ids=["disk-full", "out-of-memory"],
)
def test_worker_local_failure_while_building_is_deferred_not_counted(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    _, good_ids = _seed(harness, poisoned=0, valid=4, gpx=sample_gpx)
    calls: list[str] = []

    def fail_to_parse(raw: bytes, **kwargs: object) -> object:
        calls.append("parse")
        raise failure

    monkeypatch.setattr(ingest, "parse_track_with_timeout", fail_to_parse)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)
        assert stats["deferred_count"] == 1
        assert stats["failed_count"] == 0
        _clear_backoff(harness, good_ids)

    assert len(calls) == SILVER_REPLAY_MAX_ATTEMPTS
    stages = [_stage(harness, sid) for sid in good_ids]
    assert all(s.silver_replay_dead_lettered_at is None for s in stages)
    assert all(s.silver_replay_attempts == 0 for s in stages)


@pytest.mark.parametrize(
    "failure",
    [
        TrackParseError("not a track"),
        ValueError("bad payload"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    ],
    ids=["parse-error", "value-error", "unicode-error"],
)
def test_data_failure_while_building_still_counts_toward_the_dead_letter(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def fail_to_parse(raw: bytes, **kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(ingest, "parse_track_with_timeout", fail_to_parse)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert _stage(harness, sid).silver_replay_dead_lettered_at is not None


def test_replay_parses_bronze_in_the_isolated_timeout_parser(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    isolated_calls: list[object] = []

    def isolated(raw: bytes, **kwargs: object) -> object:
        isolated_calls.append(kwargs.get("filename"))
        return _REAL_PARSER(raw, **kwargs)  # type: ignore[arg-type]

    def in_process(raw: bytes, **kwargs: object) -> object:
        raise AssertionError("replay must not parse in the worker process")

    monkeypatch.setattr(ingest, "parse_track_with_timeout", isolated)
    monkeypatch.setattr(ingest, "parse_track_bytes", in_process, raising=False)

    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 1
    assert isolated_calls == [_stage(harness, sid).bronze_object_key]


def test_parser_timeout_counts_toward_the_dead_letter(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def hang(raw: bytes, **kwargs: object) -> object:
        raise TrackParseError("Track parsing exceeded wall-clock limit of 15.0s")

    monkeypatch.setattr(ingest, "parse_track_with_timeout", hang)
    for _ in range(SILVER_REPLAY_MAX_ATTEMPTS):
        with harness.session_factory() as db:
            replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    stage = _stage(harness, sid)
    assert stage.silver_replay_dead_lettered_at is not None
    assert "wall-clock" in (stage.silver_replay_last_error or "")


def _seed_second_project(h: AppHarness, gpx: bytes, *, stages: int) -> list[uuid.UUID]:
    # Created later than everything _seed made, so its stages sort last in the queue.
    ids: list[uuid.UUID] = []
    with h.session_factory() as db:
        owner = db.scalars(select(Project.owner_user_id)).first()
        assert owner is not None
        project = Project(owner_user_id=owner, title="second")
        db.add(project)
        db.flush()
        for i in range(stages):
            sid = uuid.uuid4()
            key = f"bronze/{sid}.gpx"
            h.store.put_bytes(key, gpx, content_type="application/gpx+xml")
            db.add(
                Stage(
                    id=sid,
                    project_id=project.id,
                    source_type="gpx",
                    source_format="gpx",
                    name=f"second {i}",
                    stage_order=i,
                    bronze_object_key=key,
                    silver_object_key=f"silver/{sid}.parquet",
                    etl_version=0,
                    bronze_sha256="x" * 64,
                    point_count=0,
                    distance_m=0.0,
                    created_at=_EPOCH + timedelta(days=1, seconds=i),
                )
            )
            ids.append(sid)
        db.commit()
    return ids


def test_photos_are_aligned_once_per_project_right_after_its_last_stage(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, first_project = _seed(harness, poisoned=0, valid=2, gpx=sample_gpx)
    second_project = _seed_second_project(harness, sample_gpx, stages=1)
    events: list[str] = []
    real_put = harness.store.put_bytes

    def tracking_put(key: str, data: bytes, **kwargs: object) -> None:
        if key.endswith(".parquet") and key.startswith("silver/") and "_events" not in key:
            stage_stem = Path(key).stem.split("_", 1)[0]
            events.append(f"silver:{stage_stem}")
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    def fake_align(db: object, store: object, project_id: uuid.UUID) -> list[object]:
        events.append(f"align:{project_id}")
        return []

    monkeypatch.setattr(harness.store, "put_bytes", tracking_put)
    monkeypatch.setattr(ingest, "align_project_photos", fake_align)
    with harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    first_pid = _stage(harness, first_project[0]).project_id
    second_pid = _stage(harness, second_project[0]).project_id
    expected = [
        f"silver:{first_project[0]}",
        f"silver:{first_project[1]}",
        f"align:{first_pid}",
        f"silver:{second_project[0]}",
        f"align:{second_pid}",
    ]
    assert events == expected


def test_photo_alignment_survives_a_crash_in_a_later_project(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, first_project = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    (crashing,) = _seed_second_project(harness, sample_gpx, stages=1)
    aligned: list[uuid.UUID] = []
    monkeypatch.setattr(
        ingest, "align_project_photos", lambda db, store, pid: aligned.append(pid) or []
    )

    def crash(raw: bytes, **kwargs: object) -> object:
        raise KeyboardInterrupt

    real_parse = ingest.parse_track_with_timeout

    def parse(raw: bytes, **kwargs: object) -> object:
        if b"crash-marker" in raw:
            crash(raw)
        return real_parse(raw, **kwargs)  # type: ignore[arg-type]

    harness.store.put_bytes(
        _stage(harness, crashing).bronze_object_key,
        b"crash-marker",
        content_type="application/gpx+xml",
    )
    monkeypatch.setattr(ingest, "parse_track_with_timeout", parse)
    with pytest.raises(KeyboardInterrupt), harness.session_factory() as db:
        replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert aligned == [_stage(harness, first_project[0]).project_id]


def test_photo_alignment_failure_is_logged_with_traceback_and_does_not_fail_the_run(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def failing_align(db: object, store: object, project_id: uuid.UUID) -> list[object]:
        raise RuntimeError("alignment exploded")

    monkeypatch.setattr(ingest, "align_project_photos", failing_align)
    with harness.session_factory() as db:
        stats = replay_outdated_silver_stages(db, harness.store, target_etl_version=TARGET)

    assert stats["replayed_count"] == 1
    assert _stage(harness, sid).etl_version == TARGET
    records = [r for r in caplog.records if "alignment" in r.getMessage().lower()]
    assert records
    assert records[0].exc_info is not None


def test_migration_adds_and_drops_replay_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite:///{tmp_path / 'alembic_0019.db'}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    api_dir = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(api_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(api_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    new_cols = {
        "silver_replay_attempts",
        "silver_replay_last_error",
        "silver_replay_failed_etl_version",
        "silver_replay_dead_lettered_at",
        "silver_replay_next_attempt_at",
        "silver_replay_deferrals",
        "silver_replay_leased_until",
    }

    def stage_columns() -> set[str]:
        engine = create_db_engine(db_url)
        try:
            return {c["name"] for c in inspect(engine).get_columns("stages")}
        finally:
            engine.dispose()

    alembic_command.upgrade(cfg, "head")
    alembic_command.check(cfg)
    assert new_cols <= stage_columns()

    alembic_command.downgrade(cfg, "0018_usage_cost_events")
    assert new_cols.isdisjoint(stage_columns())

    alembic_command.upgrade(cfg, "head")
    assert new_cols <= stage_columns()


def test_new_stage_silver_key_retries_on_suffix_collision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trip_api import services

    project_id = uuid.uuid4()
    stage_id = uuid.uuid4()
    colliding = uuid.UUID("11111111-1111-1111-1111-111111111111")
    distinct = uuid.UUID("22222222-2222-2222-2222-222222222222")
    previous_key = f"silver/{project_id}/{stage_id}_{colliding.hex[:8]}.parquet"

    candidates = iter([colliding, colliding, distinct])
    monkeypatch.setattr(services.uuid, "uuid4", lambda: next(candidates))
    rotated = services.new_stage_silver_key(project_id, stage_id, previous_key=previous_key)
    assert rotated == f"silver/{project_id}/{stage_id}_{distinct.hex[:8]}.parquet"

    monkeypatch.setattr(services.uuid, "uuid4", lambda: colliding)
    with pytest.raises(RuntimeError, match="distinct Silver key"):
        services.new_stage_silver_key(project_id, stage_id, previous_key=previous_key)


def test_replay_rotates_silver_key_and_deletes_old_key_only_after_commit(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    before = _stage(harness, sid)
    old_silver_key = before.silver_object_key
    harness.store.put_bytes(
        old_silver_key, b"old-silver", content_type="application/vnd.apache.parquet"
    )
    assert harness.store.exists(old_silver_key)

    old_exists_at_commit: list[bool] = []
    new_exists_at_commit: list[bool] = []
    with harness.session_factory() as db:
        real_commit = db.commit

        def spy_commit() -> None:
            row = db.get(Stage, sid)
            if row is not None and row.etl_version == TARGET:
                old_exists_at_commit.append(harness.store.exists(old_silver_key))
                new_exists_at_commit.append(harness.store.exists(row.silver_object_key))
            real_commit()

        monkeypatch.setattr(db, "commit", spy_commit)
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == "replayed"
    after = _stage(harness, sid)
    assert after.silver_object_key != old_silver_key
    assert re.fullmatch(
        rf"silver/{re.escape(str(after.project_id))}/{re.escape(str(after.id))}_[0-9a-f]{{8}}\.parquet",
        after.silver_object_key,
    )
    assert old_exists_at_commit == [True]
    assert new_exists_at_commit == [True]
    assert not harness.store.exists(old_silver_key)
    assert harness.store.exists(after.silver_object_key)


def test_replay_succeeds_and_logs_warning_when_old_silver_delete_fails(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    old_silver_key = _stage(harness, sid).silver_object_key
    real_delete = harness.store.delete

    def failing_delete(key: str) -> None:
        if key == old_silver_key:
            raise OSError("delete denied")
        real_delete(key)

    monkeypatch.setattr(harness.store, "delete", failing_delete)
    with harness.session_factory() as db:
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == "replayed"
    after = _stage(harness, sid)
    assert after.silver_object_key != old_silver_key
    assert harness.store.exists(after.silver_object_key)
    records = [r for r in caplog.records if old_silver_key in r.getMessage()]
    assert records
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None


@pytest.mark.parametrize(
    ("exc_factory", "expected_outcome"),
    [
        (lambda: OperationalError("COMMIT", {}, Exception("db lost")), "deferred"),
        (lambda: RuntimeError("commit failed"), "failed"),
    ],
)
def test_replay_commit_failure_deletes_new_silver_and_keeps_old_row_and_object(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Callable[[], Exception],
    expected_outcome: str,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    before = _stage(harness, sid)
    old_silver_key = before.silver_object_key
    harness.store.put_bytes(
        old_silver_key, b"old-silver", content_type="application/vnd.apache.parquet"
    )
    written_new_keys: list[str] = []
    real_put = harness.store.put_bytes

    def track_put(key: str, data: bytes, **kwargs: object) -> None:
        if (
            key.startswith(f"silver/{before.project_id}/{before.id}_")
            and key.endswith(".parquet")
            and not key.endswith("_events.parquet")
        ):
            written_new_keys.append(key)
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(harness.store, "put_bytes", track_put)
    with harness.session_factory() as db:
        import contextlib

        real_commit = db.commit
        tripped = False

        def fail_replay_commit() -> None:
            nonlocal tripped
            row = db.get(Stage, sid)
            if not tripped and row is not None and row.etl_version == TARGET:
                tripped = True
                raise exc_factory()
            real_commit()

        # Default pysqlite autocommits RELEASE SAVEPOINT without an explicit outer BEGIN;
        # bypass the nested savepoint here so db.rollback() mirrors Postgres commit failure.
        monkeypatch.setattr(db, "begin_nested", contextlib.nullcontext)
        monkeypatch.setattr(db, "commit", fail_replay_commit)
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == expected_outcome
    assert len(written_new_keys) == 1
    assert not harness.store.exists(written_new_keys[0])
    assert harness.store.exists(old_silver_key)
    after = _stage(harness, sid)
    assert after.silver_object_key == old_silver_key
    assert after.etl_version == 0


@pytest.mark.parametrize(
    ("exc_factory", "expected_outcome"),
    [
        (lambda: ValueError("bad summary"), "failed"),
        (lambda: OperationalError("UPDATE", {}, Exception("db blip")), "deferred"),
    ],
)
def test_replay_apply_failure_deletes_new_silver_and_keeps_old_row_and_object(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Callable[[], Exception],
    expected_outcome: str,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    before = _stage(harness, sid)
    old_silver_key = before.silver_object_key
    harness.store.put_bytes(
        old_silver_key, b"old-silver", content_type="application/vnd.apache.parquet"
    )
    written_new_keys: list[str] = []
    real_put = harness.store.put_bytes

    def track_put(key: str, data: bytes, **kwargs: object) -> None:
        if (
            key.startswith(f"silver/{before.project_id}/{before.id}_")
            and key.endswith(".parquet")
            and not key.endswith("_events.parquet")
        ):
            written_new_keys.append(key)
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    def fail_apply(*args: object, **kwargs: object) -> None:
        raise exc_factory()

    monkeypatch.setattr(harness.store, "put_bytes", track_put)
    monkeypatch.setattr(ingest, "_apply_stage_artifacts", fail_apply)
    with harness.session_factory() as db:
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == expected_outcome
    assert len(written_new_keys) == 1
    assert not harness.store.exists(written_new_keys[0])
    assert harness.store.exists(old_silver_key)
    after = _stage(harness, sid)
    assert after.silver_object_key == old_silver_key
    assert after.etl_version == 0


@pytest.mark.parametrize(
    ("exc_factory", "expected_outcome"),
    [
        (lambda: ValueError("corrupt events"), "failed"),
        (lambda: ConnectionError("store outage"), "deferred"),
    ],
)
def test_replay_cache_write_failure_deletes_new_silver_and_keeps_old_row_and_object(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Callable[[], Exception],
    expected_outcome: str,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    before = _stage(harness, sid)
    old_silver_key = before.silver_object_key
    harness.store.put_bytes(
        old_silver_key, b"old-silver", content_type="application/vnd.apache.parquet"
    )
    written_new_keys: list[str] = []
    real_put = harness.store.put_bytes

    def track_put(key: str, data: bytes, **kwargs: object) -> None:
        if (
            key.startswith(f"silver/{before.project_id}/{before.id}_")
            and key.endswith(".parquet")
            and not key.endswith("_events.parquet")
        ):
            written_new_keys.append(key)
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    def fail_events(*args: object, **kwargs: object) -> None:
        raise exc_factory()

    monkeypatch.setattr(harness.store, "put_bytes", track_put)
    monkeypatch.setattr(ingest, "store_stage_events", fail_events)
    with harness.session_factory() as db:
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == expected_outcome
    assert len(written_new_keys) == 1
    assert not harness.store.exists(written_new_keys[0])
    assert harness.store.exists(old_silver_key)
    after = _stage(harness, sid)
    assert after.silver_object_key == old_silver_key
    assert after.etl_version == 0


def test_replay_silver_write_failure_cleans_up_new_silver_key(
    harness: AppHarness, sample_gpx: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    before = _stage(harness, sid)
    old_silver_key = before.silver_object_key
    harness.store.put_bytes(
        old_silver_key, b"old-silver", content_type="application/vnd.apache.parquet"
    )
    written_new_keys: list[str] = []
    real_put = harness.store.put_bytes

    def partial_put(key: str, data: bytes, **kwargs: object) -> None:
        real_put(key, data, **kwargs)  # type: ignore[arg-type]
        if (
            key.startswith(f"silver/{before.project_id}/{before.id}_")
            and key.endswith(".parquet")
            and not key.endswith("_events.parquet")
        ):
            written_new_keys.append(key)
            raise ConnectionError("upload timed out after landing")

    monkeypatch.setattr(harness.store, "put_bytes", partial_put)
    with harness.session_factory() as db:
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == "deferred"
    assert len(written_new_keys) == 1
    assert not harness.store.exists(written_new_keys[0])
    assert harness.store.exists(old_silver_key)
    after = _stage(harness, sid)
    assert after.silver_object_key == old_silver_key
    assert after.etl_version == 0


@pytest.mark.parametrize(
    "check_exc_factory",
    [
        lambda: OperationalError("SELECT", {}, Exception("db still down")),
        lambda: InterfaceError("SELECT", {}, Exception("connection closed")),
    ],
)
def test_replay_write_phase_db_outage_still_deletes_new_silver_and_defers(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    check_exc_factory: Callable[[], Exception],
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)
    before = _stage(harness, sid)
    old_silver_key = before.silver_object_key
    harness.store.put_bytes(
        old_silver_key, b"old-silver", content_type="application/vnd.apache.parquet"
    )
    written_new_keys: list[str] = []
    real_put = harness.store.put_bytes

    def track_put(key: str, data: bytes, **kwargs: object) -> None:
        if (
            key.startswith(f"silver/{before.project_id}/{before.id}_")
            and key.endswith(".parquet")
            and not key.endswith("_events.parquet")
        ):
            written_new_keys.append(key)
        real_put(key, data, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(harness.store, "put_bytes", track_put)
    with harness.session_factory() as db:
        import contextlib

        real_commit = db.commit
        real_stage_exists = ingest._stage_exists
        tripped = False

        def fail_commit() -> None:
            nonlocal tripped
            row = db.get(Stage, sid)
            if not tripped and row is not None and row.etl_version == TARGET:
                tripped = True
                raise OperationalError("COMMIT", {}, Exception("db down"))
            real_commit()

        def fail_stage_exists(session: object, target_stage_id: uuid.UUID) -> bool:
            if tripped:
                raise check_exc_factory()
            return real_stage_exists(session, target_stage_id)  # type: ignore[arg-type]

        monkeypatch.setattr(db, "begin_nested", contextlib.nullcontext)
        monkeypatch.setattr(db, "commit", fail_commit)
        monkeypatch.setattr(ingest, "_stage_exists", fail_stage_exists)
        result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == "deferred"
    assert len(written_new_keys) == 1
    assert not harness.store.exists(written_new_keys[0])
    assert harness.store.exists(old_silver_key)
    after = _stage(harness, sid)
    assert after.silver_object_key == old_silver_key
    assert after.etl_version == 0


def test_replay_logs_the_traceback_when_the_stage_existence_check_fails(
    harness: AppHarness,
    sample_gpx: bytes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, (sid,) = _seed(harness, poisoned=0, valid=1, gpx=sample_gpx)

    def fail_put(key: str, data: bytes, **kwargs: object) -> None:
        raise RuntimeError("store write failed")

    def fail_stage_exists(session: object, target_stage_id: uuid.UUID) -> bool:
        raise OperationalError("SELECT", {}, Exception("db down"))

    monkeypatch.setattr(harness.store, "put_bytes", fail_put)
    monkeypatch.setattr(ingest, "_stage_exists", fail_stage_exists)
    with caplog.at_level(logging.WARNING, logger="trip_api.ingest"):
        with harness.session_factory() as db:
            result = ingest.replay_one_stage(db, harness.store, sid, target_etl_version=TARGET)

    assert result.outcome == "deferred"
    records = [r for r in caplog.records if "Could not check whether stage" in r.getMessage()]
    assert len(records) == 1
    assert records[0].exc_info is not None
