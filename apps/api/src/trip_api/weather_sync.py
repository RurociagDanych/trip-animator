"""Weather Sync: hourly sampling of stages, shared weather cache and queued sync jobs."""

from __future__ import annotations

import logging
import time
import uuid
from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from trip_object_store import ObjectStore
from trip_telemetry import query_stage_telemetry_rows
from trip_telemetry.stage_timeline import iso_to_epoch_ms

from trip_api.db import Stage, WeatherCache, WeatherSyncJob
from trip_api.deps import ensure_utc
from trip_api.services import get_project_stages, materialize_silver_parquet
from trip_api.weather_provider import (
    WeatherProvider,
    WeatherProviderError,
    WeatherQuotaError,
    WeatherRecord,
)

logger = logging.getLogger(__name__)

CELL_DEGREES = 0.05
_CELLS_PER_DEGREE = 20
_HOUR = timedelta(hours=1)

WEATHER_LEASE_SECONDS = 180
DEFAULT_BUDGET_S = 20.0
DEFAULT_MAX_ATTEMPTS = 3
ACTIVE_STATUSES = ("queued", "running")

# A stage longer than this is almost always bad timestamps, and every hour costs a billed record.
MAX_HOURS_PER_STAGE = 24 * 14


@dataclass(frozen=True, slots=True)
class TrackSample:
    """One Silver point: UTC time and raw position."""

    ts: datetime
    lat: float
    lon: float


@dataclass(frozen=True, slots=True)
class HourSample:
    """One full UTC hour of a stage and the cache cell where the marker was at that hour."""

    hour: datetime
    lat_cell: float
    lon_cell: float


def weather_cell(lat: float, lon: float) -> tuple[float, float]:
    """Round a point to its 0.05 degree cache cell.

    Computed as an integer cell index divided by 20 so equal cells always give
    bit-identical floats, which the cache uses as primary key parts.
    """
    return (
        round(lat * _CELLS_PER_DEGREE) / _CELLS_PER_DEGREE,
        round(lon * _CELLS_PER_DEGREE) / _CELLS_PER_DEGREE,
    )


def _floor_hour(ts: datetime) -> datetime:
    return ts.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def sample_hours(points: Sequence[TrackSample]) -> list[HourSample]:
    """Sample a stage at every full UTC hour from the hour at or before its first point.

    The last sample is the hour at or after the last point. The position of an hour is
    the point closest in time, which clamps to the first or last point at the ends.
    Raises ValueError when the stage spans more than MAX_HOURS_PER_STAGE hours.
    """
    if not points:
        return []
    ordered = sorted(points, key=lambda p: p.ts)
    first_hour = _floor_hour(ordered[0].ts)
    last_floor = _floor_hour(ordered[-1].ts)
    last_hour = last_floor if last_floor == ordered[-1].ts.astimezone(UTC) else last_floor + _HOUR
    hour_count = int((last_hour - first_hour) / _HOUR) + 1
    if hour_count > MAX_HOURS_PER_STAGE:
        raise ValueError(f"Stage spans {hour_count} hours, above the {MAX_HOURS_PER_STAGE} cap")

    epochs = [p.ts.timestamp() for p in ordered]
    samples: list[HourSample] = []
    for offset in range(hour_count):
        hour = first_hour + offset * _HOUR
        target = hour.timestamp()
        idx = bisect_left(epochs, target)
        if idx == 0:
            nearest = ordered[0]
        elif idx == len(ordered):
            nearest = ordered[-1]
        else:
            before, after = ordered[idx - 1], ordered[idx]
            nearest = before if target - epochs[idx - 1] <= epochs[idx] - target else after
        lat_cell, lon_cell = weather_cell(nearest.lat, nearest.lon)
        samples.append(HourSample(hour=hour, lat_cell=lat_cell, lon_cell=lon_cell))
    return samples


_CacheKey = tuple[float, float, datetime]


def plan_stage_samples(store: ObjectStore, stage: Stage) -> list[HourSample] | None:
    """Return the hourly samples of a stage from its Silver telemetry, honouring trims.

    Returns None when the stage cannot have weather: no timestamps, no GPS, an empty
    trim window or a time span above the hour cap.
    """
    if not stage.has_timestamps or stage.min_lat is None:
        return None
    try:
        with materialize_silver_parquet(store, stage) as parquet_path:
            _, rows = query_stage_telemetry_rows(
                parquet_path,
                trim_start_s=stage.trim_start_s,
                trim_end_s=stage.trim_end_s,
            )
    except ValueError:
        return None
    points = [
        TrackSample(
            ts=datetime.fromtimestamp(iso_to_epoch_ms(row.ts_utc) / 1000, UTC),
            lat=row.lat,
            lon=row.lon,
        )
        for row in rows
        if row.ts_utc is not None
    ]
    try:
        return sample_hours(points) or None
    except ValueError:
        return None


def _key(sample: HourSample) -> _CacheKey:
    return (sample.lat_cell, sample.lon_cell, sample.hour)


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
    db.rollback()
    if provider is None:
        return _fail(db, claim, "provider_error")

    stages = get_project_stages(db, project_id)
    db.commit()

    plans: dict[uuid.UUID, list[HourSample]] = {}
    skipped: list[str] = []
    for stage in stages:
        samples = plan_stage_samples(store, stage)
        if samples is None:
            skipped.append(str(stage.id))
        else:
            plans[stage.id] = samples

    all_samples = [s for samples in plans.values() for s in samples]
    cached = set(load_cached_weather(db, all_samples))
    remaining: dict[uuid.UUID, set[_CacheKey]] = {
        stage_id: {_key(s) for s in samples} - cached for stage_id, samples in plans.items()
    }
    owners: dict[_CacheKey, list[uuid.UUID]] = {}
    queue: list[HourSample] = []
    queued: set[_CacheKey] = set()
    for stage_id, samples in plans.items():
        for sample in samples:
            key = _key(sample)
            owners.setdefault(key, []).append(stage_id)
            if key not in cached and key not in queued:
                queued.add(key)
                queue.append(sample)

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

    fetched = 0
    for sample in queue:
        if should_stop() or (fetched > 0 and budget_spent()):
            return _yield_job(db, claim)
        try:
            record = provider.fetch_hour(sample.lat_cell, sample.lon_cell, sample.hour)
        except WeatherQuotaError:
            return _fail(db, claim, "quota_exhausted")
        except WeatherProviderError:
            return _fail(db, claim, "provider_error")
        fetched += 1

        key = _key(sample)
        for stage_id in owners[key]:
            remaining[stage_id].discard(key)
        now = datetime.now(UTC)
        job = _load_job(db, claim)
        if job is None:
            db.rollback()
            _store_unowned_record(db, sample, record, provider.name, now)
            return "lost"
        job.stages_done = done_count()
        job.lease_expires_at = now + timedelta(seconds=WEATHER_LEASE_SECONDS)
        if db.get(WeatherCache, (sample.lat_cell, sample.lon_cell, sample.hour)) is None:
            db.add(_cache_row(sample, record, provider.name, now))
        try:
            db.commit()
        except IntegrityError:
            # Another sync stored the same hour first; its row is equivalent, keep progress.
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


def _cache_row(
    sample: HourSample, record: WeatherRecord, provider_name: str, now: datetime
) -> WeatherCache:
    return WeatherCache(
        lat_cell=sample.lat_cell,
        lon_cell=sample.lon_cell,
        hour_utc=sample.hour,
        temperature_c=record.temperature_c,
        wind_speed_kmh=record.wind_speed_kmh,
        wind_direction_deg=record.wind_direction_deg,
        precipitation_mm=record.precipitation_mm,
        condition=record.condition,
        icon=record.icon,
        provider=provider_name,
        fetched_at=now,
    )


def _store_unowned_record(
    db: Session, sample: HourSample, record: WeatherRecord, provider_name: str, now: datetime
) -> None:
    """Keep a billed record that a worker fetched just before it lost its job."""
    if db.get(WeatherCache, (sample.lat_cell, sample.lon_cell, sample.hour)) is not None:
        return
    db.add(_cache_row(sample, record, provider_name, now))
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
    holds the shared ingest loop for long. One request still runs to its own timeout, and
    every job makes at least one request per call. A claim counts as an attempt unless the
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


def load_stage_weather(
    db: Session, store: ObjectStore, stages: Sequence[Stage]
) -> list[tuple[Stage, list[WeatherCache]]]:
    """Return the cached hourly weather of each stage in hour order.

    Hours not yet in the cache are left out; stages that cannot have weather get an
    empty list. Reads Silver telemetry, so it must not run inside a write transaction.
    """
    result: list[tuple[Stage, list[WeatherCache]]] = []
    for stage in stages:
        samples = plan_stage_samples(store, stage)
        if samples is None:
            result.append((stage, []))
            continue
        cached = load_cached_weather(db, samples)
        result.append((stage, [cached[_key(s)] for s in samples if _key(s) in cached]))
    return result
