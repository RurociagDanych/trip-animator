"""Weather Sync: hourly sampling of stages, shared weather cache and queued sync jobs."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql.elements import ColumnElement
from trip_object_store import ObjectStore

from trip_api.db import Stage, WeatherCache, WeatherStagePlan, WeatherStageSample, WeatherSyncJob
from trip_api.deps import ensure_utc
from trip_api.services import get_project_stages
from trip_api.weather_plan import (
    HourSample,
    SkipReason,
    StagePlan,
    plan_stage,
    stage_fingerprint,
)
from trip_api.weather_provider import (
    WeatherProvider,
    WeatherProviderError,
    WeatherQuotaError,
    WeatherRecord,
)

logger = logging.getLogger(__name__)

WEATHER_LEASE_SECONDS = 180
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BUDGET_S = 20.0
ACTIVE_STATUSES = ("queued", "running")


_CacheKey = tuple[float, float, datetime]
_DayKey = tuple[float, float, date]


def _key(sample: HourSample) -> _CacheKey:
    return (sample.lat_cell, sample.lon_cell, sample.hour)


def _day_key(key: _CacheKey) -> _DayKey:
    return (key[0], key[1], key[2].date())


def load_cached_weather(
    db: Session, samples: Sequence[HourSample]
) -> dict[_CacheKey, WeatherCache]:
    """Return the cache rows that exist for the cells and hours of the samples."""
    if not samples:
        return {}
    wanted = {_key(s) for s in samples}
    rows = db.scalars(
        select(WeatherCache).where(
            WeatherCache.lat_cell.in_({k[0] for k in wanted}),
            WeatherCache.lon_cell.in_({k[1] for k in wanted}),
            WeatherCache.hour_utc.in_({k[2] for k in wanted}),
        )
    ).all()
    found: dict[_CacheKey, WeatherCache] = {}
    for row in rows:
        key = (row.lat_cell, row.lon_cell, ensure_utc(row.hour_utc))
        if key in wanted:
            found[key] = row
    return found


def _eligible_condition(now: datetime) -> ColumnElement[bool]:
    return or_(
        and_(
            WeatherSyncJob.status == "queued",
            or_(WeatherSyncJob.lease_expires_at.is_(None), WeatherSyncJob.lease_expires_at <= now),
        ),
        and_(WeatherSyncJob.status == "running", WeatherSyncJob.lease_expires_at <= now),
    )


def _finish(job: WeatherSyncJob, status: str, error_code: str | None, now: datetime) -> None:
    job.status = status
    job.error_code = error_code
    job.lease_expires_at = None
    job.finished_at = now


@dataclass(frozen=True, slots=True)
class _Claim:
    """A job id with the token that proves this worker still owns its lease."""

    job_id: uuid.UUID
    token: uuid.UUID


def _claim(
    db: Session, *, batch_size: int, max_attempts: int, now: datetime
) -> tuple[list[_Claim], int]:
    """Lease queued or lease-expired jobs and commit, so no row lock outlives this call."""
    stmt = (
        select(WeatherSyncJob)
        .where(_eligible_condition(now))
        .order_by(WeatherSyncJob.created_at.asc())
        .limit(batch_size)
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    claimed: list[_Claim] = []
    exhausted = 0
    for job in db.scalars(stmt).all():
        if job.attempt_count >= max_attempts:
            _finish(job, "failed", "provider_error", now)
            job.claim_token = None
            exhausted += 1
            continue
        job.status = "running"
        job.attempt_count += 1
        job.claim_token = uuid.uuid4()
        job.lease_expires_at = now + timedelta(seconds=WEATHER_LEASE_SECONDS)
        job.started_at = job.started_at or now
        claimed.append(_Claim(job.id, job.claim_token))
    db.commit()
    return claimed, exhausted


def _load_job(db: Session, claim: _Claim) -> WeatherSyncJob | None:
    """Return the job only while this worker's claim token still owns it.

    On PostgreSQL the row stays locked until the caller commits. Callers write and
    commit at once, so no lock spans provider or object-store I/O.
    """
    stmt = (
        select(WeatherSyncJob)
        .where(
            WeatherSyncJob.id == claim.job_id,
            WeatherSyncJob.status == "running",
            WeatherSyncJob.claim_token == claim.token,
        )
        .execution_options(populate_existing=True)
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def _lost(db: Session) -> str:
    db.rollback()
    return "lost"


def _yield_job(db: Session, claim: _Claim) -> str:
    """Return a running job to the queue; the claim it used is refunded."""
    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    job.status = "queued"
    job.lease_expires_at = None
    job.claim_token = None
    job.attempt_count = max(0, job.attempt_count - 1)
    db.commit()
    return "requeued"


def _run_job(
    db: Session,
    store: ObjectStore,
    provider: WeatherProvider | None,
    claim: _Claim,
    *,
    should_stop: Callable[[], bool],
    budget_spent: Callable[[], bool],
) -> str:
    """Run one claimed job; returns succeeded, failed, requeued, lost or gone.

    Every database transaction is committed before the next provider call, so no row
    lock or open transaction spans network I/O. The job yields (requeued, attempt
    refunded) on a stop request or once the time budget is spent after some progress.
    """
    job = db.get(WeatherSyncJob, claim.job_id)
    if job is None:
        return "gone"
    project_id = job.project_id
    created_at = ensure_utc(job.created_at)
    db.rollback()
    if provider is None:
        return _fail(db, claim, "provider_error")

    stages = get_project_stages(db, project_id)
    stored = {
        plan.stage_id: plan
        for plan in db.scalars(
            select(WeatherStagePlan).where(WeatherStagePlan.stage_id.in_([s.id for s in stages]))
        )
    }
    db.commit()

    units = 0
    for stage in stages:
        if _plan_is_current(stored.get(stage.id), stage, created_at):
            continue
        if should_stop() or (units > 0 and budget_spent()):
            return _yield_job(db, claim)
        plan = plan_stage(store, stage)
        outcome = _save_plan(db, claim, stage, plan)
        if outcome is not None:
            return outcome
        units += 1

    plans, skipped = _load_plans(db, stages)
    all_samples = [s for samples in plans.values() for s in samples]
    cached = set(load_cached_weather(db, all_samples))
    remaining: dict[uuid.UUID, set[_CacheKey]] = {
        stage_id: {_key(s) for s in samples} - cached for stage_id, samples in plans.items()
    }
    owners: dict[_CacheKey, list[uuid.UUID]] = {}
    queue: list[_DayKey] = []
    queued: set[_DayKey] = set()
    for stage_id, samples in plans.items():
        for sample in samples:
            key = _key(sample)
            owners.setdefault(key, []).append(stage_id)
            day_key = _day_key(key)
            if key not in cached and day_key not in queued:
                queued.add(day_key)
                queue.append(day_key)

    def done_count() -> int:
        return sum(1 for missing in remaining.values() if not missing)

    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    job.stages_total = len(plans)
    job.stages_done = done_count()
    job.skipped_stage_ids = skipped
    job.lease_expires_at = datetime.now(UTC) + timedelta(seconds=WEATHER_LEASE_SECONDS)
    db.commit()

    for lat_cell, lon_cell, day in queue:
        if should_stop() or (units > 0 and budget_spent()):
            return _yield_job(db, claim)
        try:
            records = provider.fetch_day(lat_cell, lon_cell, day)
        except WeatherQuotaError:
            return _fail(db, claim, "quota_exhausted")
        except WeatherProviderError:
            return _fail(db, claim, "provider_error")
        units += 1

        for hour in records:
            for stage_id in owners.get((lat_cell, lon_cell, hour), ()):
                remaining[stage_id].discard((lat_cell, lon_cell, hour))
        now = datetime.now(UTC)
        job = _load_job(db, claim)
        if job is None:
            db.rollback()
            _store_unowned_day(db, lat_cell, lon_cell, records, provider.name, now)
            return "lost"
        job.stages_done = done_count()
        job.lease_expires_at = now + timedelta(seconds=WEATHER_LEASE_SECONDS)
        _add_missing_hours(db, lat_cell, lon_cell, records, provider.name, now)
        try:
            db.commit()
        except IntegrityError:
            # Another sync stored the same day first; its rows are equivalent, keep progress.
            db.rollback()
            job = _load_job(db, claim)
            if job is None:
                return _lost(db)
            job.stages_done = done_count()
            job.lease_expires_at = now + timedelta(seconds=WEATHER_LEASE_SECONDS)
            db.commit()

    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    job.stages_done = job.stages_total
    _finish(job, "succeeded", None, datetime.now(UTC))
    job.claim_token = None
    db.commit()
    return "succeeded"


def _plan_is_current(plan: WeatherStagePlan | None, stage: Stage, job_created_at: datetime) -> bool:
    """Tell whether a stored plan can be reused instead of reading Silver again.

    An unreadable stage is retried by each new sync (the failure may be transient) but
    not by every slice of the same sync.
    """
    if plan is None or plan.fingerprint != stage_fingerprint(stage):
        return False
    if plan.skip_reason == "unreadable":
        return ensure_utc(plan.planned_at) >= job_created_at
    return True


def _save_plan(db: Session, claim: _Claim, stage: Stage, plan: StagePlan) -> str | None:
    """Store a stage plan and renew the lease; returns an outcome when the job is lost."""
    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    now = datetime.now(UTC)
    stage_id = stage.id
    db.execute(delete(WeatherStageSample).where(WeatherStageSample.stage_id == stage_id))
    row = db.get(WeatherStagePlan, stage_id)
    if row is None:
        row = WeatherStagePlan(stage_id=stage_id)
        db.add(row)
    row.fingerprint = stage_fingerprint(stage)
    row.skip_reason = plan.skip_reason
    row.planned_at = now
    db.add_all(
        WeatherStageSample(
            stage_id=stage_id, hour_utc=s.hour, lat_cell=s.lat_cell, lon_cell=s.lon_cell
        )
        for s in plan.samples
    )
    job.lease_expires_at = now + timedelta(seconds=WEATHER_LEASE_SECONDS)
    try:
        db.commit()
    except (IntegrityError, StaleDataError):
        # The stage was deleted while its Silver file was read: a new plan row hits the
        # stage foreign key, an existing one was removed by the cascade.
        db.rollback()
    return None


def _load_plans(
    db: Session, stages: Sequence[Stage]
) -> tuple[dict[uuid.UUID, list[HourSample]], list[str]]:
    """Return the stored samples of planned stages and the ids of the skipped stages."""
    ids = [s.id for s in stages]
    skip = {
        plan.stage_id: plan.skip_reason
        for plan in db.scalars(select(WeatherStagePlan).where(WeatherStagePlan.stage_id.in_(ids)))
    }
    by_stage: dict[uuid.UUID, list[HourSample]] = {
        s.id: [] for s in stages if s.id in skip and skip[s.id] is None
    }
    rows = db.execute(
        select(WeatherStageSample)
        .where(WeatherStageSample.stage_id.in_(list(by_stage)))
        .order_by(WeatherStageSample.stage_id, WeatherStageSample.hour_utc)
    ).scalars()
    for row in rows:
        by_stage[row.stage_id].append(
            HourSample(ensure_utc(row.hour_utc), row.lat_cell, row.lon_cell)
        )
    plans = {stage_id: samples for stage_id, samples in by_stage.items() if samples}
    skipped = [str(s.id) for s in stages if s.id not in plans]
    db.commit()
    return plans, skipped


def _cache_row(
    lat_cell: float,
    lon_cell: float,
    hour: datetime,
    record: WeatherRecord,
    provider_name: str,
    now: datetime,
) -> WeatherCache:
    return WeatherCache(
        lat_cell=lat_cell,
        lon_cell=lon_cell,
        hour_utc=hour,
        temperature_c=record.temperature_c,
        wind_speed_kmh=record.wind_speed_kmh,
        wind_direction_deg=record.wind_direction_deg,
        precipitation_mm=record.precipitation_mm,
        condition=record.condition,
        icon=record.icon,
        provider=provider_name,
        fetched_at=now,
    )


def _add_missing_hours(
    db: Session,
    lat_cell: float,
    lon_cell: float,
    records: dict[datetime, WeatherRecord],
    provider_name: str,
    now: datetime,
) -> None:
    """Add the fetched hours that the cache does not hold yet; cached rows stay as they are."""
    stored = {
        ensure_utc(hour)
        for hour in db.scalars(
            select(WeatherCache.hour_utc).where(
                WeatherCache.lat_cell == lat_cell,
                WeatherCache.lon_cell == lon_cell,
                WeatherCache.hour_utc.in_(list(records)),
            )
        )
    }
    db.add_all(
        _cache_row(lat_cell, lon_cell, hour, record, provider_name, now)
        for hour, record in records.items()
        if hour not in stored
    )


def _store_unowned_day(
    db: Session,
    lat_cell: float,
    lon_cell: float,
    records: dict[datetime, WeatherRecord],
    provider_name: str,
    now: datetime,
) -> None:
    """Keep the 24 billed records that a worker fetched just before it lost its job."""
    _add_missing_hours(db, lat_cell, lon_cell, records, provider_name, now)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def _fail(db: Session, claim: _Claim, error_code: str) -> str:
    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    _finish(job, "failed", error_code, datetime.now(UTC))
    job.claim_token = None
    db.commit()
    return "failed"


def process_pending_weather_syncs(
    db: Session,
    store: ObjectStore,
    provider: WeatherProvider | None,
    *,
    batch_size: int = 1,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    should_stop: Callable[[], bool] | None = None,
    now: datetime | None = None,
    budget_s: float = DEFAULT_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """Claim queued or lease-expired Weather Syncs and run them for at most `budget_s`.

    Provider requests are strictly sequential. Once the budget is spent a job is put
    back in the queue and resumes from the cache on the next call, so weather work never
    holds the shared ingest loop for long. Each call does at least one unit of work per
    job, either a stage plan (a Silver read, without a timeout) or one provider request
    for one cell and UTC day (bounded by its own timeout). A claim counts as an attempt unless the
    job yields, so only a crash (an expired lease) or an unexpected error uses attempts, up
    to `max_attempts`.
    """
    stop = should_stop or (lambda: False)
    deadline = clock() + budget_s
    current = ensure_utc(now) if now is not None else datetime.now(UTC)
    claims, exhausted = _claim(db, batch_size=batch_size, max_attempts=max_attempts, now=current)
    counts = {
        "claimed": len(claims),
        "succeeded": 0,
        "failed": exhausted,
        "requeued": 0,
        "lost": 0,
    }
    for claim in claims:
        try:
            outcome = _run_job(
                db,
                store,
                provider,
                claim,
                should_stop=stop,
                budget_spent=lambda: clock() >= deadline,
            )
        except Exception as exc:
            db.rollback()
            logger.warning(
                "Weather sync %s failed unexpectedly: %s", claim.job_id, type(exc).__name__
            )
            continue
        if outcome in counts:
            counts[outcome] += 1
    return counts


@dataclass(frozen=True, slots=True)
class StageWeather:
    """Stored weather of one stage: its state, skip reason and the cached hours in order."""

    stage: Stage
    state: Literal["ready", "needs_sync", "skipped"]
    skip_reason: SkipReason | None
    rows: list[WeatherCache]


def load_stage_weather(db: Session, stages: Sequence[Stage]) -> list[StageWeather]:
    """Return the cached hourly weather of each stage from its stored Weather Sync plan.

    Never reads Silver. A stage with no plan, or whose plan fingerprint no longer matches
    the stage, is `needs_sync`. Hours the provider has not delivered yet are left out.
    """
    ids = [s.id for s in stages]
    plans = {
        plan.stage_id: plan
        for plan in db.scalars(select(WeatherStagePlan).where(WeatherStagePlan.stage_id.in_(ids)))
    }
    ready = {
        s.id
        for s in stages
        if (plan := plans.get(s.id)) is not None
        and plan.skip_reason is None
        and plan.fingerprint == stage_fingerprint(s)
    }
    rows_by_stage: dict[uuid.UUID, list[WeatherCache]] = {stage_id: [] for stage_id in ready}
    if ready:
        joined = db.execute(
            select(WeatherStageSample.stage_id, WeatherCache)
            .join(
                WeatherCache,
                and_(
                    WeatherCache.lat_cell == WeatherStageSample.lat_cell,
                    WeatherCache.lon_cell == WeatherStageSample.lon_cell,
                    WeatherCache.hour_utc == WeatherStageSample.hour_utc,
                ),
            )
            .where(WeatherStageSample.stage_id.in_(list(ready)))
            .order_by(WeatherStageSample.stage_id, WeatherStageSample.hour_utc)
        )
        for stage_id, cache_row in joined:
            rows_by_stage[stage_id].append(cache_row)

    result: list[StageWeather] = []
    for stage in stages:
        plan = plans.get(stage.id)
        if plan is None or plan.fingerprint != stage_fingerprint(stage):
            result.append(StageWeather(stage, "needs_sync", None, []))
        elif plan.skip_reason is not None:
            result.append(StageWeather(stage, "skipped", cast(SkipReason, plan.skip_reason), []))
        else:
            result.append(StageWeather(stage, "ready", None, rows_by_stage[stage.id]))
    return result
