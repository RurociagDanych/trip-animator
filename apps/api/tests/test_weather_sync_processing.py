from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import delete, func, select, text
from test_postgres_concurrency import (  # noqa: F401  # registers isolated PostgreSQL fixtures
    pg_app_factory,
    pg_temp_db_url,
)
from trip_api.cli import run_ingest_worker_loop
from trip_api.db import Stage, WeatherCache, WeatherStagePlan, WeatherStageSample, WeatherSyncJob
from trip_api.weather_plan import stage_fingerprint
from trip_api.weather_provider import WeatherProviderError, WeatherQuotaError
from weather_support import FakeClock, FakeProvider, World, cells_of, make_gpx

if TYPE_CHECKING:
    from conftest import AppHarness

_START = datetime(2026, 6, 19, 8, 20, tzinfo=UTC)
_FAR = 0.5


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def sync_harness(request: pytest.FixtureRequest, harness: AppHarness) -> AppHarness:
    if request.param == "sqlite":
        return harness
    app, settings, engine, sessions, store = request.getfixturevalue("pg_app_factory")()
    return type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)


def test_sync_fetches_one_day_per_cell_and_succeeds(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
    job_id = world.queue_sync()
    provider = FakeProvider()

    result = world.run(provider)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("succeeded", None)
    assert (job.stages_total, job.stages_done) == (1, 1)
    assert job.skipped_stage_ids == []
    assert job.finished_at is not None
    assert job.lease_expires_at is None
    assert cells_of(provider) == [(47.0, 8.0), (47.5, 8.0), (48.0, 8.0)]
    assert world.cache_count() == 3 * 24
    assert result["claimed"] == 1
    assert result["succeeded"] == 1


def test_one_day_fetch_fills_all_24_hours_of_the_cell(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=0.01))
    world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    assert provider.calls == [(47.0, 8.0, date(2026, 6, 19))]
    with sync_harness.session_factory() as db:
        hours = db.scalars(select(WeatherCache.hour_utc).order_by(WeatherCache.hour_utc)).all()
    assert [(h.day, h.hour) for h in hours] == [(19, hour) for hour in range(24)]


def test_a_second_stage_in_the_same_cell_and_day_makes_no_new_call(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=0.01))
    world.queue_sync()
    first = FakeProvider()
    world.run(first)
    world.add_stage(make_gpx(_START + timedelta(hours=6), 3, dlat=0.01, lat0=47.05))
    world.queue_sync()
    second = FakeProvider()

    world.run(second)

    assert len(first.calls) == 1
    assert second.calls == []
    assert world.cache_count() == 24


def test_a_stage_over_midnight_fetches_each_utc_day_once(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(datetime(2026, 6, 19, 22, 30, tzinfo=UTC), 4, dlat=0.01))
    world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    assert [day for _, _, day in provider.calls] == [date(2026, 6, 19), date(2026, 6, 20)]
    assert world.cache_count() == 48


def test_provider_is_called_with_cell_coordinates_and_the_utc_day(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2, lat0=47.0123, lon0=8.1471))
    world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    assert provider.calls[0] == (47.0, 8.25, date(2026, 6, 19))


def test_cached_hours_shared_between_stages_and_syncs_are_not_fetched_again(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
    world.add_stage(make_gpx(_START + timedelta(hours=1), 2, lat0=47.5, dlat=_FAR))
    world.queue_sync()
    first = FakeProvider()

    world.run(first)

    assert len(first.calls) == 3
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


def test_stage_without_a_stored_bounding_box_is_planned_from_its_points(
    sync_harness: AppHarness,
) -> None:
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
    assert job.skipped_stage_ids == []
    assert (job.status, job.stages_total, job.stages_done) == ("succeeded", 1, 1)
    assert cells_of(provider) == [(47.0, 8.0)]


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

    world.run(FakeProvider())

    with sync_harness.session_factory() as db:
        hours = db.scalars(
            select(WeatherStageSample.hour_utc)
            .where(WeatherStageSample.stage_id == stage_id)
            .order_by(WeatherStageSample.hour_utc)
        ).all()
    assert [h.hour for h in hours] == [9, 10, 11]


def test_quota_error_fails_the_sync_keeps_cached_days_and_a_retry_fetches_the_rest(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
    job_id = world.queue_sync()
    provider = FakeProvider(errors={3: WeatherQuotaError("quota")})

    world.run(provider)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("failed", "quota_exhausted")
    assert job.finished_at is not None
    assert job.lease_expires_at is None
    assert world.cache_count() == 2 * 24
    assert (job.stages_total, job.stages_done) == (1, 0)

    world.queue_sync()
    retry = FakeProvider()
    world.run(retry)
    assert cells_of(retry) == [(48.0, 8.0)]
    assert world.cache_count() == 3 * 24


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
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
    world.queue_sync()
    visible: list[int] = []

    def peek(call_number: int) -> None:
        visible.append(world.cache_count())

    world.run(FakeProvider(on_call=peek))

    assert visible == [0, 24, 48]


def test_progress_counts_finished_stages_while_the_sync_runs(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 2, dlat=_FAR))
    world.add_stage(make_gpx(_START, 2, lat0=48.0, dlat=_FAR))
    job_id = world.queue_sync()
    seen: list[tuple[str, int, int]] = []

    def peek(call_number: int) -> None:
        job = world.job(job_id)
        seen.append((job.status, job.stages_total, job.stages_done))

    world.run(FakeProvider(on_call=peek))

    assert [done for _, _, done in seen] == [0, 0, 1, 1]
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
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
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
    assert cells_of(provider) == [(48.0, 8.0)]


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
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
    job_id = world.queue_sync()
    provider = FakeProvider()

    world.run(provider, should_stop=lambda: len(provider.calls) >= 1)

    job = world.job(job_id)
    assert job.status == "queued"
    assert job.lease_expires_at is None
    assert world.cache_count() == 24

    resumed = FakeProvider()
    world.run(resumed)
    assert cells_of(resumed) == [(47.5, 8.0), (48.0, 8.0)]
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
    assert provider.calls == [(47.0, 8.0, date(2026, 6, 19))]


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
    assert len(first.calls) == 1


def test_budget_yield_requeues_keeps_progress_and_does_not_count_an_attempt(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 9, dlat=_FAR))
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
    assert world.cache_count() == 8 * 24

    final = world.run(provider, budget_s=2.0, clock=clock)

    assert final["succeeded"] == 1
    assert world.job(job_id).status == "succeeded"
    assert len(provider.calls) == 9
    assert len(set(cells_of(provider))) == 9


def test_a_spent_budget_still_allows_one_unit_of_work_per_run(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
    job_id = world.queue_sync()
    provider = FakeProvider()

    for expected in (0, 1, 2):
        world.run(provider, budget_s=0.0)
        assert len(provider.calls) == expected
        assert world.job(job_id).status == "queued"

    world.run(provider, budget_s=0.0)

    assert world.job(job_id).status == "succeeded"
    assert len(provider.calls) == 3


def test_worker_loop_applies_the_configured_budget_per_iteration(harness: AppHarness) -> None:
    world = World(harness)
    world.add_stage(make_gpx(_START, 4, dlat=_FAR))
    job_id = world.queue_sync()
    provider = FakeProvider()

    run_ingest_worker_loop(
        harness.settings.model_copy(update={"weather_sync_budget_s": 0.0}),
        poll_interval_s=0.01,
        max_iterations=3,
        weather_provider=provider,
    )

    assert len(provider.calls) == 2
    assert world.job(job_id).status == "queued"


def test_stale_worker_stops_writing_after_its_job_was_reclaimed(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3, dlat=_FAR))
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


def test_sync_stores_the_stage_samples_with_the_stage_fingerprint(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    stage_id = world.add_stage(make_gpx(_START, 3, lat0=47.0123, lon0=8.0471))
    world.queue_sync()

    world.run(FakeProvider())

    with sync_harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        plan = db.get(WeatherStagePlan, stage_id)
        samples = db.scalars(
            select(WeatherStageSample)
            .where(WeatherStageSample.stage_id == stage_id)
            .order_by(WeatherStageSample.hour_utc)
        ).all()
        assert plan is not None
        assert (plan.fingerprint, plan.skip_reason) == (stage_fingerprint(stage), None)
        assert [s.hour_utc.hour for s in samples] == [8, 9, 10, 11]
        assert (samples[0].lat_cell, samples[0].lon_cell) == (47.0, 8.0)


def test_resumed_slices_do_not_read_silver_again(
    sync_harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import trip_api.weather_sync as weather_sync

    planned: list[uuid.UUID] = []
    real = weather_sync.plan_stage

    def counting(store: Any, stage: Stage) -> Any:
        planned.append(stage.id)
        return real(store, stage)

    monkeypatch.setattr(weather_sync, "plan_stage", counting)
    world = World(sync_harness)
    world.add_stage(make_gpx(_START, 3))
    world.add_stage(make_gpx(_START, 3, lat0=48.0))
    job_id = world.queue_sync()
    provider = FakeProvider()

    for _ in range(20):
        world.run(provider, budget_s=0.0)
        if world.job(job_id).status == "succeeded":
            break

    assert world.job(job_id).status == "succeeded"
    assert len(planned) == 2
    assert len(provider.calls) == 4


def test_planning_counts_against_the_budget_and_keeps_its_progress(
    sync_harness: AppHarness,
) -> None:
    world = World(sync_harness)
    for lat0 in (47.0, 48.0, 49.0):
        world.add_stage(make_gpx(_START, 2, lat0=lat0))
    job_id = world.queue_sync()
    provider = FakeProvider()

    first = world.run(provider, budget_s=0.0)

    assert first["requeued"] == 1
    assert provider.calls == []
    with sync_harness.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(WeatherStagePlan)) == 1
    assert world.job(job_id).attempt_count == 0


def test_unreadable_silver_skips_only_that_stage(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    good = world.add_stage(make_gpx(_START, 2))
    broken = world.add_stage(make_gpx(_START, 2, lat0=48.0))
    with sync_harness.session_factory() as db:
        stage = db.get(Stage, broken)
        assert stage is not None
        sync_harness.store.delete(stage.silver_object_key)
    job_id = world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    job = world.job(job_id)
    assert (job.status, job.error_code) == ("succeeded", None)
    assert job.skipped_stage_ids == [str(broken)]
    assert (job.stages_total, job.stages_done) == (1, 1)
    assert cells_of(provider) == [(47.0, 8.0)]
    with sync_harness.session_factory() as db:
        plan = db.get(WeatherStagePlan, broken)
        assert plan is not None
        assert plan.skip_reason == "unreadable"
        assert db.get(WeatherStagePlan, good) is not None


def test_stage_over_the_hour_cap_is_skipped_and_not_counted(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    long_stage = world.add_stage(make_gpx(_START, 2, step_min=60 * 24 * 15))
    short_stage = world.add_stage(make_gpx(_START, 2))
    job_id = world.queue_sync()
    provider = FakeProvider()

    world.run(provider)

    job = world.job(job_id)
    assert job.skipped_stage_ids == [str(long_stage)]
    assert str(short_stage) not in job.skipped_stage_ids
    assert (job.stages_total, job.stages_done) == (1, 1)
    assert cells_of(provider) == [(47.0, 8.0)]
    with sync_harness.session_factory() as db:
        plan = db.get(WeatherStagePlan, long_stage)
        assert plan is not None
        assert plan.skip_reason == "too_long"


def test_a_changed_trim_replans_the_stage_on_the_next_sync(sync_harness: AppHarness) -> None:
    world = World(sync_harness)
    stage_id = world.add_stage(
        make_gpx(datetime(2026, 6, 19, 8, 0, tzinfo=UTC), 24, step_min=10, dlat=0.001)
    )
    world.queue_sync()
    world.run(FakeProvider())
    with sync_harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.trim_start_s = 75 * 60.0
        stage.trim_end_s = 150 * 60.0
        db.commit()
    world.queue_sync()

    world.run(FakeProvider())

    with sync_harness.session_factory() as db:
        hours = db.scalars(
            select(WeatherStageSample.hour_utc)
            .where(WeatherStageSample.stage_id == stage_id)
            .order_by(WeatherStageSample.hour_utc)
        ).all()
    assert [h.hour for h in hours] == [9, 10, 11]


def test_replan_of_a_stage_whose_plan_vanished_does_not_leave_the_sync_running(
    sync_harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import trip_api.weather_sync as weather_sync

    world = World(sync_harness)
    stage_id = world.add_stage(make_gpx(_START, 2))
    world.queue_sync()
    world.run(FakeProvider())
    with sync_harness.session_factory() as db:
        plan = db.get(WeatherStagePlan, stage_id)
        assert plan is not None
        plan.fingerprint = "outdated"
        db.commit()
    real = weather_sync.plan_stage

    def plan_while_the_stage_is_deleted(store: Any, stage: Stage) -> Any:
        with sync_harness.session_factory() as other:
            other.execute(delete(WeatherStagePlan).where(WeatherStagePlan.stage_id == stage.id))
            other.commit()
        return real(store, stage)

    monkeypatch.setattr(weather_sync, "plan_stage", plan_while_the_stage_is_deleted)
    job_id = world.queue_sync()

    world.run(FakeProvider())

    job = world.job(job_id)
    assert job.status != "running"
    assert job.attempt_count <= 1
