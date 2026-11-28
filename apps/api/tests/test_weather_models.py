from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from trip_api.db import Project, WeatherCache, WeatherSyncJob, create_db_engine
from trip_api.db import User as UserRow
from trip_api.security import hash_password
from trip_api.weather_plan import weather_cell


def _migrated_engine(tmp_path: Path):
    db_url = f"sqlite:///{tmp_path / 'weather.db'}"
    api_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(api_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(api_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    command.check(cfg)
    return create_db_engine(db_url)


def test_migration_creates_cache_without_user_or_project_columns(tmp_path: Path) -> None:
    engine = _migrated_engine(tmp_path)
    try:
        columns = {c["name"] for c in inspect(engine).get_columns("weather_cache")}
    finally:
        engine.dispose()

    assert columns == {
        "lat_cell",
        "lon_cell",
        "hour_utc",
        "temperature_c",
        "wind_speed_kmh",
        "wind_direction_deg",
        "precipitation_mm",
        "condition",
        "icon",
        "provider",
        "fetched_at",
    }


def test_migration_creates_sync_job_table_with_lease_fields(tmp_path: Path) -> None:
    engine = _migrated_engine(tmp_path)
    try:
        columns = {c["name"] for c in inspect(engine).get_columns("weather_sync_jobs")}
    finally:
        engine.dispose()

    assert {
        "id",
        "project_id",
        "owner_user_id",
        "status",
        "stages_total",
        "stages_done",
        "skipped_stage_ids",
        "error_code",
        "attempt_count",
        "lease_expires_at",
        "claim_token",
        "created_at",
        "started_at",
        "finished_at",
        "updated_at",
    } <= columns


def test_cache_rejects_a_second_row_for_the_same_cell_and_hour(harness) -> None:
    hour = datetime(2026, 6, 19, 10, tzinfo=UTC)
    with harness.session_factory() as db:
        db.add(WeatherCache(lat_cell=47.05, lon_cell=8.3, hour_utc=hour, provider="fake"))
        db.commit()
        db.add(WeatherCache(lat_cell=47.05, lon_cell=8.3, hour_utc=hour, provider="fake"))
        with pytest.raises(IntegrityError):
            db.commit()


def _project(db) -> tuple[Project, UserRow]:
    user = UserRow(
        email="w@example.test",
        display_name="w",
        password_hash=hash_password("correct-horse-battery-staple"),
        is_active=True,
    )
    db.add(user)
    db.flush()
    project = Project(owner_user_id=user.id, title="Trip", settings_json={})
    db.add(project)
    db.flush()
    return project, user


def test_only_one_active_sync_per_project_but_finished_ones_do_not_count(harness) -> None:
    with harness.session_factory() as db:
        project, user = _project(db)
        first = WeatherSyncJob(project_id=project.id, owner_user_id=user.id, status="queued")
        db.add(first)
        db.commit()

        db.add(WeatherSyncJob(project_id=project.id, owner_user_id=user.id, status="running"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        first.status = "succeeded"
        db.commit()
        db.add(WeatherSyncJob(project_id=project.id, owner_user_id=user.id, status="queued"))
        db.commit()


def test_sync_job_defaults_to_queued_with_no_progress(harness) -> None:
    with harness.session_factory() as db:
        project, user = _project(db)
        job = WeatherSyncJob(project_id=project.id, owner_user_id=user.id)
        db.add(job)
        db.commit()
        db.refresh(job)

        assert job.status == "queued"
        assert (job.stages_total, job.stages_done, job.attempt_count) == (0, 0, 0)
        assert job.skipped_stage_ids == []
        assert job.error_code is None


def test_sync_job_rejects_an_unknown_status_and_error_code(harness) -> None:
    with harness.session_factory() as db:
        project, user = _project(db)
        db.add(WeatherSyncJob(project_id=project.id, owner_user_id=user.id, status="paused"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        db.add(
            WeatherSyncJob(
                project_id=project.id,
                owner_user_id=user.id,
                status="failed",
                error_code="nope",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (47.0501, 8.2999, (47.05, 8.3)),
        (47.0249, 8.0251, (47.0, 8.05)),
        (-33.8688, 151.2093, (-33.85, 151.2)),
        (0.0, 0.0, (0.0, 0.0)),
        (-0.01, -0.01, (0.0, 0.0)),
    ],
)
def test_weather_cell_rounds_to_five_hundredths_of_a_degree(
    lat: float, lon: float, expected: tuple[float, float]
) -> None:
    assert weather_cell(lat, lon) == expected


def test_weather_cell_is_stable_across_repeated_roundings() -> None:
    cell = weather_cell(47.0612, 8.3187)

    assert weather_cell(*cell) == cell


def test_migration_creates_stage_plan_tables_and_job_indexes(tmp_path: Path) -> None:
    engine = _migrated_engine(tmp_path)
    try:
        inspector = inspect(engine)
        plan_columns = {c["name"] for c in inspector.get_columns("weather_stage_plans")}
        sample_columns = {c["name"] for c in inspector.get_columns("weather_stage_samples")}
        job_indexes = {i["name"] for i in inspector.get_indexes("weather_sync_jobs")}
    finally:
        engine.dispose()

    assert plan_columns == {"stage_id", "fingerprint", "skip_reason", "planned_at"}
    assert sample_columns == {"stage_id", "hour_utc", "lat_cell", "lon_cell"}
    assert {
        "ix_weather_sync_jobs_project_created",
        "ix_weather_sync_jobs_owner_user_id",
        "ix_weather_sync_jobs_status_lease_created",
        "uq_weather_sync_jobs_active_project",
    } <= job_indexes


def test_raw_insert_without_skipped_stage_ids_gets_an_empty_list(harness) -> None:
    with harness.session_factory() as db:
        project, user = _project(db)
        db.execute(
            text(
                "INSERT INTO weather_sync_jobs (id, project_id, owner_user_id) "
                "VALUES (:id, :project_id, :owner)"
            ),
            {"id": uuid.uuid4().hex, "project_id": project.id.hex, "owner": user.id.hex},
        )
        db.commit()
        job = db.scalars(select(WeatherSyncJob)).one()
        assert job.skipped_stage_ids == []
