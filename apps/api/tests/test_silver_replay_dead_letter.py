from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import inspect, select
from trip_api.cli import run_replay_silver
from trip_api.db import AuditEvent, Project, Stage, create_db_engine
from trip_api.ingest import SILVER_REPLAY_MAX_ATTEMPTS, replay_outdated_silver_stages

if TYPE_CHECKING:
    from conftest import AppHarness

TARGET = 50
_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _seed(
    h: AppHarness,
    *,
    poisoned: int,
    valid: int,
    gpx: bytes,
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Create poisoned stages first (oldest) and valid stages after them."""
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
    failing_key = _stage(harness, good_ids[2]).silver_object_key
    real_put = harness.store.put_bytes

    def flaky_put(key: str, data: bytes, **kwargs: object) -> None:
        if key == failing_key:
            raise OSError("object store unavailable")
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
    assert "OSError" in (failed.silver_replay_last_error or "")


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
