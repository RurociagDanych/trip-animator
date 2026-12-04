"""Weather Sync: hourly sampling of stages, shared weather cache and queued sync jobs."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast

from sqlalchemy import Table, and_, delete, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql.elements import ColumnElement
from trip_object_store import ObjectStore

from trip_api.costs import (
    CostRateCard,
    CostTerminalStatus,
    compute_weather_sync_cost,
    record_usage_cost_event,
)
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
    WEATHER_METHOD_TAG,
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


_HOUR = timedelta(hours=1)
# Provider data for an hour that just ended can lag, so a missing hour gets its permanent
# empty row only after this long; a younger one is fetched again by a later sync.
_PLACEHOLDER_AFTER = timedelta(hours=6)
_CACHE_TABLE = cast(Table, WeatherCache.__table__)
_EMPTY_RECORD = WeatherRecord(None, None, None, None, None, None)

_CacheKey = tuple[float, float, datetime]
_DayKey = tuple[float, float, date]


def _key(sample: HourSample) -> _CacheKey:
    return (sample.lat_cell, sample.lon_cell, sample.hour)


def _ended(hour: datetime, now: datetime) -> bool:
    return hour + _HOUR <= now


def _day_key(key: _CacheKey) -> _DayKey:
    return (key[0], key[1], key[2].date())


def load_cached_weather(
    db: Session, samples: Sequence[HourSample]
) -> dict[_CacheKey, WeatherCache]:
    """Return the rows of the current method tag that exist for the samples' cells and hours."""
    if not samples:
        return {}
    wanted = {_key(s) for s in samples}
    rows = db.scalars(
        select(WeatherCache).where(
            WeatherCache.lat_cell.in_({k[0] for k in wanted}),
            WeatherCache.lon_cell.in_({k[1] for k in wanted}),
            WeatherCache.hour_utc.in_({k[2] for k in wanted}),
            WeatherCache.provider == WEATHER_METHOD_TAG,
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


def _finish(
    db: Session,
    job: WeatherSyncJob,
    status: CostTerminalStatus,
    error_code: str | None,
    now: datetime,
    cost_rates: CostRateCard,
) -> None:
    job.status = status
    job.error_code = error_code
    job.lease_expires_at = None
    job.finished_at = now
    duration_ms: int | None = None
    if job.started_at is not None:
        started = ensure_utc(job.started_at)
        duration_ms = max(0, int((now - started).total_seconds() * 1000.0))
    cost_usd, usage_json, rate_card_json = compute_weather_sync_cost(
        days_fetched=job.days_fetched,
        cache_hits=job.cache_hits,
        rates=cost_rates,
    )
    record_usage_cost_event(
        db,
        cost_category="weather_sync",
        project_id=job.project_id,
        source_job_id=job.id,
        backend_or_provider="visual_crossing",
        terminal_status=status,
        cost_usd=cost_usd,
        usage_json=usage_json,
        rate_card_json=rate_card_json,
        credits_charged=0,
        duration_ms=duration_ms,
        is_cache_hit=job.days_fetched == 0 and job.cache_hits > 0,
        occurred_at=now,
        operational_service="ingest",
    )


@dataclass(frozen=True, slots=True)
class _Claim:
    job_id: uuid.UUID
    token: uuid.UUID


def _claim(
    db: Session,
    *,
    batch_size: int,
    max_attempts: int,
    now: datetime,
    cost_rates: CostRateCard,
) -> tuple[list[_Claim], int]:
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
            _finish(db, job, "failed", "provider_error", now, cost_rates)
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
    now: datetime,
    should_stop: Callable[[], bool],
    budget_spent: Callable[[], bool],
    cost_rates: CostRateCard,
) -> str:
    """Run one claimed job; returns succeeded, failed, requeued, lost or gone.

    Only hours that ended before `now` are stored, so forecast values are never cached.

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
        return _fail(db, claim, "provider_error", cost_rates)
    if provider.cache_tag != WEATHER_METHOD_TAG:
        logger.error(
            "Weather provider cache tag %s does not match the tag %s that readers use",
            provider.cache_tag,
            WEATHER_METHOD_TAG,
        )
        return _fail(db, claim, "provider_error", cost_rates)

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
        stage_id: {_key(s) for s in samples if _ended(s.hour, now)} - cached
        for stage_id, samples in plans.items()
    }
    fetched_days = _days_fetched_since(db, created_at)
    owners: dict[_CacheKey, list[uuid.UUID]] = {}
    queue: list[_DayKey] = []
    queued: set[_DayKey] = set()
    for stage_id, samples in plans.items():
        for sample in samples:
            key = _key(sample)
            owners.setdefault(key, []).append(stage_id)
            day_key = _day_key(key)
            if (
                key not in cached
                and _ended(sample.hour, now)
                and day_key not in queued
                and day_key not in fetched_days
            ):
                queued.add(day_key)
                queue.append(day_key)

    def done_count() -> int:
        return sum(1 for missing in remaining.values() if not missing)

    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    if job.stages_total == 0 and job.cache_hits == 0 and job.days_fetched == 0:
        job.cache_hits = len(
            {_key(s) for s in all_samples if _ended(s.hour, now) and _key(s) in cached}
        )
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
            return _fail(db, claim, "quota_exhausted", cost_rates)
        except WeatherProviderError:
            return _fail(db, claim, "provider_error", cost_rates)
        units += 1

        fetched_at = datetime.now(UTC)
        rows = _day_rows(lat_cell, lon_cell, day, records, now, fetched_at)
        for hour in rows:
            for stage_id in owners.get((lat_cell, lon_cell, hour), ()):
                remaining[stage_id].discard((lat_cell, lon_cell, hour))
        job = _load_job(db, claim)
        if job is None:
            db.rollback()
            _store_unowned_day(db, lat_cell, lon_cell, day, rows, job_id=claim.job_id)
            return "lost"
        job.days_fetched += 1
        job.stages_done = done_count()
        job.lease_expires_at = fetched_at + timedelta(seconds=WEATHER_LEASE_SECONDS)
        _store_day(db, lat_cell, lon_cell, day, rows)
        db.commit()

    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    job.stages_done = job.stages_total
    _finish(db, job, "succeeded", None, datetime.now(UTC), cost_rates)
    job.claim_token = None
    db.commit()
    return "succeeded"


def _days_fetched_since(db: Session, since: datetime) -> set[_DayKey]:
    """Return the cell-days with a current-tag row fetched at or after `since`.

    A job never fetches such a day again: an hour the provider left out stays without a
    row for 6 hours, so the queue rebuilt by each resumed slice would bill the day again.
    """
    rows = db.execute(
        select(WeatherCache.lat_cell, WeatherCache.lon_cell, WeatherCache.hour_utc).where(
            WeatherCache.provider == WEATHER_METHOD_TAG, WeatherCache.fetched_at >= since
        )
    ).all()
    db.commit()
    return {_day_key((lat, lon, ensure_utc(hour))) for lat, lon, hour in rows}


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


def _day_rows(
    lat_cell: float,
    lon_cell: float,
    day: date,
    records: dict[datetime, WeatherRecord],
    ended_before: datetime,
    fetched_at: datetime,
) -> dict[datetime, dict[str, object]]:
    """Build the cache rows of a fetched day for the hours that ended by `ended_before`.

    An hour the provider left out gets an empty row once it ended at least 6 hours before
    `ended_before`, so the day counts as complete and later syncs do not bill it again. A
    younger missing hour gets no row and is fetched again by a later sync.
    """
    midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
    rows: dict[datetime, dict[str, object]] = {}
    missing = 0
    for offset in range(24):
        hour = midnight + timedelta(hours=offset)
        if not _ended(hour, ended_before):
            break
        record = records.get(hour)
        if record is None:
            if not _ended(hour + _PLACEHOLDER_AFTER, ended_before):
                continue
            missing += 1
            record = _EMPTY_RECORD
        rows[hour] = {
            "lat_cell": lat_cell,
            "lon_cell": lon_cell,
            "hour_utc": hour,
            "temperature_c": record.temperature_c,
            "wind_speed_kmh": record.wind_speed_kmh,
            "wind_direction_deg": record.wind_direction_deg,
            "precipitation_mm": record.precipitation_mm,
            "condition": record.condition,
            "icon": record.icon,
            "provider": WEATHER_METHOD_TAG,
            "fetched_at": fetched_at,
        }
    if missing:
        logger.warning(
            "Weather provider left out %d ended hours of cell %s,%s on %s",
            missing,
            lat_cell,
            lon_cell,
            day.isoformat(),
        )
    return rows


def _store_day(
    db: Session,
    lat_cell: float,
    lon_cell: float,
    day: date,
    rows: dict[datetime, dict[str, object]],
) -> None:
    """Store a fetched day; hours that are already cached stay as they are.

    Rows of the day written under another method tag are deleted first: they share the
    primary key, are never read, and would block the insert. The insert skips existing
    keys, so a worker that fetched the same day concurrently cannot fail this one.
    """
    if not rows:
        return
    midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
    db.execute(
        delete(WeatherCache).where(
            WeatherCache.lat_cell == lat_cell,
            WeatherCache.lon_cell == lon_cell,
            WeatherCache.hour_utc >= midnight,
            WeatherCache.hour_utc < midnight + 24 * _HOUR,
            WeatherCache.provider != WEATHER_METHOD_TAG,
        )
    )
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            postgresql.insert(_CACHE_TABLE).values(list(rows.values())).on_conflict_do_nothing()
        )
    else:
        db.execute(sqlite.insert(_CACHE_TABLE).values(list(rows.values())).on_conflict_do_nothing())


def _store_unowned_day(
    db: Session,
    lat_cell: float,
    lon_cell: float,
    day: date,
    rows: dict[datetime, dict[str, object]],
    *,
    job_id: uuid.UUID | None = None,
) -> None:
    """Keep the billed day that a worker fetched just before it lost its job."""
    _store_day(db, lat_cell, lon_cell, day, rows)
    if job_id is not None:
        try:
            with db.begin_nested():
                db.execute(
                    update(WeatherSyncJob)
                    .where(
                        WeatherSyncJob.id == job_id,
                        WeatherSyncJob.status.in_(ACTIVE_STATUSES),
                    )
                    .values(days_fetched=WeatherSyncJob.days_fetched + 1)
                )
        except Exception:
            logger.warning(
                "Best-effort days_fetched increment failed for unowned weather job %s",
                job_id,
                exc_info=True,
            )
    db.commit()


def _fail(db: Session, claim: _Claim, error_code: str, cost_rates: CostRateCard) -> str:
    job = _load_job(db, claim)
    if job is None:
        return _lost(db)
    _finish(db, job, "failed", error_code, datetime.now(UTC), cost_rates)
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
    cost_rates: CostRateCard | None = None,
) -> dict[str, int]:
    rates = cost_rates if cost_rates is not None else CostRateCard()
    stop = should_stop or (lambda: False)
    deadline = clock() + budget_s
    current = ensure_utc(now) if now is not None else datetime.now(UTC)
    claims, exhausted = _claim(
        db, batch_size=batch_size, max_attempts=max_attempts, now=current, cost_rates=rates
    )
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
                now=current,
                should_stop=stop,
                budget_spent=lambda: clock() >= deadline,
                cost_rates=rates,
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


def load_stage_weather(
    db: Session, stages: Sequence[Stage], *, now: datetime | None = None
) -> list[StageWeather]:
    """Return the cached hourly weather of each stage from its stored Weather Sync plan.

    Never reads Silver. A stage with no plan, whose plan fingerprint no longer matches the
    stage, or that has a sample hour which ended before `now` (default: the current time)
    without a cache row of the current method tag is `needs_sync`; its cached rows are
    still returned. An empty row counts as cached. Hours that have not ended are not
    expected and do not make a stage `needs_sync`.
    """
    current = ensure_utc(now) if now is not None else datetime.now(UTC)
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
    incomplete: set[uuid.UUID] = set()
    if ready:
        joined = db.execute(
            select(WeatherStageSample.stage_id, WeatherStageSample.hour_utc, WeatherCache)
            .outerjoin(
                WeatherCache,
                and_(
                    WeatherCache.lat_cell == WeatherStageSample.lat_cell,
                    WeatherCache.lon_cell == WeatherStageSample.lon_cell,
                    WeatherCache.hour_utc == WeatherStageSample.hour_utc,
                    WeatherCache.provider == WEATHER_METHOD_TAG,
                ),
            )
            .where(WeatherStageSample.stage_id.in_(list(ready)))
            .order_by(WeatherStageSample.stage_id, WeatherStageSample.hour_utc)
        )
        for stage_id, hour_utc, cache_row in joined:
            if cache_row is not None:
                rows_by_stage[stage_id].append(cache_row)
            elif _ended(ensure_utc(hour_utc), current):
                incomplete.add(stage_id)

    result: list[StageWeather] = []
    for stage in stages:
        plan = plans.get(stage.id)
        if plan is None or plan.fingerprint != stage_fingerprint(stage):
            result.append(StageWeather(stage, "needs_sync", None, []))
        elif plan.skip_reason is not None:
            result.append(StageWeather(stage, "skipped", cast(SkipReason, plan.skip_reason), []))
        else:
            state: Literal["ready", "needs_sync"] = (
                "needs_sync" if stage.id in incomplete else "ready"
            )
            result.append(StageWeather(stage, state, None, rows_by_stage[stage.id]))
    return result
