from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, select, text
from test_postgres_concurrency import (  # noqa: F401  # registers isolated PostgreSQL fixtures
    pg_app_factory,
    pg_temp_db_url,
)
from trip_api.cli import run_ingest_worker_loop
from trip_api.db import Stage, WeatherCache, WeatherSyncJob
from trip_api.weather_provider import WeatherProviderError, WeatherQuotaError, WeatherRecord
from trip_api.weather_sync import process_pending_weather_syncs

if TYPE_CHECKING:
    from conftest import AppHarness

_START = datetime(2026, 6, 19, 8, 20, tzinfo=UTC)


def make_gpx(
    start: datetime | None,
    count: int,
    *,
    step_min: int = 60,
    lat0: float = 47.0,
    lon0: float = 8.0,
    dlat: float = 0.1,
) -> bytes:
    points = []
    for i in range(count):
        stamp = (
            f"<time>{(start + timedelta(minutes=step_min * i)):%Y-%m-%dT%H:%M:%SZ}</time>"
            if start is not None
            else ""
        )
        points.append(
            f'<trkpt lat="{lat0 + dlat * i:.5f}" lon="{lon0:.5f}"><ele>500</ele>{stamp}</trkpt>'
        )
    body = "".join(points)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><name>Weather stage</name><trkseg>{body}</trkseg></trk></gpx>"
    ).encode()


@dataclass
class FakeProvider:
    name: str = "fake"
    errors: dict[int, Exception] = field(default_factory=dict)
    on_call: Callable[[int], None] | None = None
    calls: list[tuple[float, float, datetime]] = field(default_factory=list)

    def fetch_hour(self, lat: float, lon: float, hour: datetime) -> WeatherRecord:
        self.calls.append((lat, lon, hour))
        number = len(self.calls)
        if self.on_call is not None:
            self.on_call(number)
        if number in self.errors:
            raise self.errors[number]
        return WeatherRecord(
            temperature_c=hour.hour + 0.5,
            wind_speed_kmh=12.0,
            wind_direction_deg=270.0,
            precipitation_mm=0.0,
            condition="Clear",
            icon="clear-day",
        )


class World:
    """One owner with one project in a harness, plus helpers to add stages and sync jobs."""

    def __init__(self, harness: AppHarness, email: str = "weather@example.test") -> None:
        self.harness = harness
        self.user = harness.create_user(email)
        self.client, csrf = harness.login_client(email)
        self.headers = {"X-CSRF-Token": csrf}
        self.project_id = uuid.UUID(
            self.client.post(
                "/api/v1/projects", json={"title": "Weather trip"}, headers=self.headers
            ).json()["id"]
        )

    def add_stage(self, gpx: bytes) -> uuid.UUID:
        response = self.client.post(
            f"/api/v1/projects/{self.project_id}/gpx",
            files={"file": ("stage.gpx", gpx, "application/gpx+xml")},
            headers=self.headers,
        )
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["id"])

    def queue_sync(self, **overrides: Any) -> uuid.UUID:
        with self.harness.session_factory() as db:
            job = WeatherSyncJob(
                project_id=self.project_id, owner_user_id=self.user.id, **overrides
            )
            db.add(job)
            db.commit()
            return job.id

    def run(self, provider: FakeProvider | None, **kwargs: Any) -> dict[str, int]:
        with self.harness.session_factory() as db:
            return process_pending_weather_syncs(db, self.harness.store, provider, **kwargs)

    def job(self, job_id: uuid.UUID) -> WeatherSyncJob:
        with self.harness.session_factory() as db:
            job = db.get(WeatherSyncJob, job_id)
            assert job is not None
            return job

    def cache_count(self) -> int:
        with self.harness.session_factory() as db:
            return int(db.scalar(select(func.count()).select_from(WeatherCache)) or 0)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def sync_harness(request: pytest.FixtureRequest, harness: AppHarness) -> AppHarness:
    if request.param == "sqlite":
        return harness
    app, settings, engine, sessions, store = request.getfixturevalue("pg_app_factory")()
    return type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)


def _hours(provider: FakeProvider) -> list[int]:
    return [hour.hour for _, _, hour in provider.calls]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def ticking(self, provider: FakeProvider, seconds: float = 1.0) -> FakeProvider:
        provider.on_call = lambda number: setattr(self, "now", self.now + seconds)
        return provider


def test_sync_fetches_each_hour_one_by_one_and_succeeds(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()
    provider = FakeProvider()

    result = world.run(provider)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("succeeded", None)
    assert (job.stages_total, job.stages_done) == (1, 1)
    assert job.skipped_stage_ids == []
    assert job.finished_at is not None
    assert job.lease_expires_at is None
    assert _hours(provider) == [8, 9, 10, 11]
    assert world.cache_count() == 4
    assert result["claimed"] == 1
    assert result["succeeded"] == 1


def test_provider_is_called_with_cell_coordinates_and_full_hours(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2, lat0=47.0123, lon0=8.0471))
    world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    lat, lon, hour = provider.calls[0]
    assert (lat, lon) == (47.0, 8.05)
    assert hour == datetime(2026, 6, 19, 8, tzinfo=UTC)


def test_cached_hours_shared_between_stages_and_syncs_are_not_fetched_again(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    world.add_stage(make_gpx(_START + timedelta(hours=1), 2, lat0=47.1))
    world.queue_sync()
    first = FakeProvider()

    world.run(first)

    assert len(first.calls) == 4
    world.queue_sync()
    second = FakeProvider()
    world.run(second)
    assert second.calls == []


def test_stage_without_timestamps_is_skipped_and_listed(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    timed = world.add_stage(make_gpx(_START, 2))
    untimed = world.add_stage(make_gpx(None, 3))
    job_id = world.queue_sync()

    world.run(FakeProvider())

    job = world.job(job_id)
    assert job.status == "succeeded"
    assert job.skipped_stage_ids == [str(untimed)]
    assert (job.stages_total, job.stages_done) == (1, 1)
    assert str(timed) not in job.skipped_stage_ids


def test_stage_without_gps_is_skipped(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    stage_id = world.add_stage(make_gpx(_START, 2))
    with sync_harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.min_lat = None
        db.commit()
    job_id = world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    job = world.job(job_id)
    assert job.skipped_stage_ids == [str(stage_id)]
    assert (job.stages_total, job.stages_done) == (0, 0)
    assert provider.calls == []


def test_trims_limit_the_sampled_hours(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    stage_id = world.add_stage(
        make_gpx(datetime(2026, 6, 19, 8, 0, tzinfo=UTC), 24, step_min=10, dlat=0.001)
    )
    with sync_harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.trim_start_s = 75 * 60.0
        stage.trim_end_s = 150 * 60.0
        db.commit()
    world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    assert _hours(provider) == [9, 10, 11]


def test_quota_error_fails_the_sync_keeps_cached_hours_and_a_retry_fetches_the_rest(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()
    provider = FakeProvider(errors={3: WeatherQuotaError("quota")})

    world.run(provider)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("failed", "quota_exhausted")
    assert job.finished_at is not None
    assert job.lease_expires_at is None
    assert world.cache_count() == 2
    assert (job.stages_total, job.stages_done) == (1, 0)

    world.queue_sync()
    retry = FakeProvider()
    world.run(retry)
    assert _hours(retry) == [10, 11]
    assert world.cache_count() == 4


def test_provider_error_fails_the_sync_with_provider_error(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()

    world.run(FakeProvider(errors={1: WeatherProviderError("boom")}))

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("failed", "provider_error")
    assert world.cache_count() == 0


def test_each_result_is_committed_before_the_next_request(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    world.queue_sync()
    visible: list[int] = []

    def peek(call_number: int) -> None:
        visible.append(world.cache_count())

    world.run(FakeProvider(on_call=peek))

    assert visible == [0, 1, 2, 3]


def test_progress_counts_finished_stages_while_the_sync_runs(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2))
    world.add_stage(make_gpx(_START, 2, lat0=48.0))
    job_id = world.queue_sync()
    seen: list[tuple[str, int, int]] = []

    def peek(call_number: int) -> None:
        job = world.job(job_id)
        seen.append((job.status, job.stages_total, job.stages_done))

    world.run(FakeProvider(on_call=peek))

    assert [done for _, _, done in seen] == [0, 0, 0, 1, 1, 1]
    assert {(status, total) for status, total, _ in seen} == {("running", 2)}
    assert world.job(job_id).stages_done == 2


def test_claim_marks_the_job_running_with_a_lease_and_counts_the_attempt(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()
    observed: list[WeatherSyncJob] = []

    world.run(FakeProvider(on_call=lambda n: observed.append(world.job(job_id))))

    during = observed[0]
    assert during.status == "running"
    assert during.attempt_count == 1
    assert during.started_at is not None
    assert during.lease_expires_at is not None


def test_running_job_with_a_live_lease_is_left_alone(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync(
        status="running", lease_expires_at=datetime.now(UTC) + timedelta(minutes=5)
    )
    provider = FakeProvider()

    result = world.run(provider)

    assert result["claimed"] == 0
    assert provider.calls == []
    assert world.job(job_id).status == "running"


def test_running_job_with_an_expired_lease_is_reclaimed_and_resumes_from_the_cache(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()
    world.run(FakeProvider(errors={3: WeatherProviderError("boom")}))
    with sync_harness.session_factory() as db:
        job = db.get(WeatherSyncJob, job_id)
        assert job is not None
        job.status = "running"
        job.error_code = None
        job.attempt_count = 1
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    provider = FakeProvider()

    world.run(provider)

    job = world.job(job_id)
    assert job.status == "succeeded"
    assert job.attempt_count == 2
    assert _hours(provider) == [10, 11]


def test_job_past_the_attempt_cap_fails_without_calling_the_provider(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync(
        status="running",
        attempt_count=3,
        lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    provider = FakeProvider()

    world.run(provider, max_attempts=3)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("failed", "provider_error")
    assert provider.calls == []


def test_missing_provider_fails_the_sync_with_provider_error(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()

    world.run(None)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("failed", "provider_error")


def test_stop_request_requeues_the_job_and_keeps_its_progress(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()
    provider = FakeProvider()

    world.run(provider, should_stop=lambda: len(provider.calls) >= 1)

    job = world.job(job_id)
    assert job.status == "queued"
    assert job.lease_expires_at is None
    assert world.cache_count() == 1

    resumed = FakeProvider()
    world.run(resumed)
    assert _hours(resumed) == [9, 10, 11]
    assert world.job(job_id).status == "succeeded"


def test_sync_deleted_during_the_run_does_not_crash_the_worker(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()

    def delete_job(call_number: int) -> None:
        if call_number == 1:
            with sync_harness.session_factory() as db:
                db.delete(db.get(WeatherSyncJob, job_id))
                db.commit()

    provider = FakeProvider(on_call=delete_job)

    world.run(provider)

    assert len(provider.calls) == 1


def test_worker_loop_picks_up_a_queued_sync(harness: AppHarness) -> None:
    world = World(harness)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()
    provider = FakeProvider()

    run_ingest_worker_loop(
        harness.settings,
        poll_interval_s=0.01,
        max_iterations=1,
        weather_provider=provider,
    )

    assert world.job(job_id).status == "succeeded"
    assert _hours(provider) == [8, 9, 10]


@pytest.mark.postgres
def test_no_row_lock_is_held_while_the_provider_is_called(
    harness: AppHarness, request: pytest.FixtureRequest
) -> None:
    app, settings, engine, sessions, store = request.getfixturevalue("pg_app_factory")()
    h = type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)
    world = World(h)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()
    lock_results: list[bool] = []

    def try_lock(call_number: int) -> None:
        with sessions() as other:
            try:
                other.execute(
                    text("SELECT id FROM weather_sync_jobs WHERE id = :id FOR UPDATE NOWAIT"),
                    {"id": job_id},
                )
                lock_results.append(True)
            except Exception:
                lock_results.append(False)
            finally:
                other.rollback()
            idle = other.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND state = 'idle in transaction'"
                )
            ).scalar_one()
            lock_results.append(idle == 0)

    world.run(FakeProvider(on_call=try_lock))

    assert lock_results and all(lock_results)


@pytest.mark.postgres
def test_concurrent_workers_claim_a_queued_sync_only_once(
    harness: AppHarness, request: pytest.FixtureRequest
) -> None:
    app, settings, engine, sessions, store = request.getfixturevalue("pg_app_factory")()
    h = type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)
    world = World(h)
    world.add_stage(make_gpx(_START, 2))
    world.queue_sync()
    entered = threading.Event()
    release = threading.Event()

    def hold(call_number: int) -> None:
        entered.set()
        assert release.wait(timeout=10)

    first = FakeProvider(on_call=hold)
    worker = threading.Thread(target=lambda: world.run(first))
    worker.start()
    try:
        assert entered.wait(timeout=10)
        second = FakeProvider()
        result = world.run(second)
        assert result["claimed"] == 0
        assert second.calls == []
    finally:
        release.set()
        worker.join(timeout=10)
    assert len(first.calls) == 3


def test_budget_yield_requeues_keeps_progress_and_does_not_count_an_attempt(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 9))
    job_id = world.queue_sync()
    clock = FakeClock()
    provider = clock.ticking(FakeProvider())

    outcomes = []
    for _ in range(4):
        outcomes.append(world.run(provider, budget_s=2.0, clock=clock))
        job = world.job(job_id)
        assert (job.status, job.attempt_count, job.lease_expires_at) == ("queued", 0, None)
        clock.now = 0.0

    assert [o["requeued"] for o in outcomes] == [1, 1, 1, 1]
    assert len(provider.calls) == 8
    assert world.cache_count() == 8

    final = world.run(provider, budget_s=2.0, clock=clock)

    assert final["succeeded"] == 1
    assert world.job(job_id).status == "succeeded"
    assert len(provider.calls) == 10
    assert len({hour for _, _, hour in provider.calls}) == 10


def test_a_spent_budget_still_allows_one_request_per_run(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()
    provider = FakeProvider()

    for expected in (1, 2):
        world.run(provider, budget_s=0.0)
        assert len(provider.calls) == expected
        assert world.job(job_id).status == "queued"

    world.run(provider, budget_s=0.0)

    assert world.job(job_id).status == "succeeded"
    assert len(provider.calls) == 3


def test_worker_loop_applies_the_configured_budget_per_iteration(harness: AppHarness) -> None:
    world = World(harness)
    world.add_stage(make_gpx(_START, 4))
    job_id = world.queue_sync()
    provider = FakeProvider()

    run_ingest_worker_loop(
        harness.settings.model_copy(update={"weather_sync_budget_s": 0.0}),
        poll_interval_s=0.01,
        max_iterations=2,
        weather_provider=provider,
    )

    assert len(provider.calls) == 2
    assert world.job(job_id).status == "queued"


def test_stale_worker_stops_writing_after_its_job_was_reclaimed(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    job_id = world.queue_sync()
    second = FakeProvider()
    inner: list[dict[str, int]] = []

    def expire_and_let_another_worker_take_over(call_number: int) -> None:
        if call_number != 1:
            return
        with sync_harness.session_factory() as db:
            job = db.get(WeatherSyncJob, job_id)
            assert job is not None
            job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        inner.append(world.run(second, should_stop=lambda: len(second.calls) >= 1))

    first = FakeProvider(on_call=expire_and_let_another_worker_take_over)

    outer = world.run(first)

    assert inner[0]["requeued"] == 1
    assert (outer["lost"], outer["succeeded"]) == (1, 0)
    assert len(first.calls) == 1
    job = world.job(job_id)
    assert (job.status, job.lease_expires_at) == ("queued", None)
    assert job.attempt_count == 1


@pytest.mark.postgres
def test_claim_skips_a_queued_row_that_another_session_has_locked(
    harness: AppHarness, request: pytest.FixtureRequest
) -> None:
    app, settings, engine, sessions, store = request.getfixturevalue("pg_app_factory")()
    h = type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)
    world = World(h)
    world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()
    provider = FakeProvider()
    results: list[dict[str, int]] = []

    with sessions() as holder:
        holder.execute(
            text("SELECT id FROM weather_sync_jobs WHERE id = :id FOR UPDATE"), {"id": job_id}
        )
        worker = threading.Thread(target=lambda: results.append(world.run(provider)))
        worker.start()
        worker.join(timeout=5)
        finished = not worker.is_alive()
        holder.rollback()
    worker.join(timeout=10)

    assert finished
    assert results[0]["claimed"] == 0
    assert provider.calls == []
