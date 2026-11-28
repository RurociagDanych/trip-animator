"""Weather Sync start and status, and the cached Activity Weather of a project."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from trip_api.db import WeatherSyncJob
from trip_api.deps import (
    AppSettings,
    CsrfAuth,
    CurrentAuth,
    DbSession,
    ensure_utc,
    get_weather_provider,
)
from trip_api.rate_limit import check_rate_limit
from trip_api.schemas import (
    ActivityWeatherOut,
    StageWeatherOut,
    WeatherSampleOut,
    WeatherSyncErrorCode,
    WeatherSyncOut,
    WeatherSyncStateOut,
    WeatherSyncStatus,
)
from trip_api.services import get_owned_project, get_project_stages, write_audit_event
from trip_api.weather_provider import WeatherProvider
from trip_api.weather_sync import ACTIVE_STATUSES, load_stage_weather

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["weather"])

WeatherProviderDep = Annotated[WeatherProvider | None, Depends(get_weather_provider)]


def _sync_to_out(job: WeatherSyncJob) -> WeatherSyncOut:
    return WeatherSyncOut(
        id=job.id,
        project_id=job.project_id,
        status=cast(WeatherSyncStatus, job.status),
        stages_total=job.stages_total,
        stages_done=job.stages_done,
        skipped_stage_ids=[uuid.UUID(stage_id) for stage_id in job.skipped_stage_ids],
        error_code=cast(WeatherSyncErrorCode | None, job.error_code),
        created_at=ensure_utc(job.created_at),
        started_at=ensure_utc(job.started_at) if job.started_at else None,
        finished_at=ensure_utc(job.finished_at) if job.finished_at else None,
    )


def _active_sync(db: DbSession, project_id: uuid.UUID) -> WeatherSyncJob | None:
    return db.scalar(
        select(WeatherSyncJob).where(
            WeatherSyncJob.project_id == project_id,
            WeatherSyncJob.status.in_(ACTIVE_STATUSES),
        )
    )


@router.post("/weather-sync", response_model=WeatherSyncOut, status_code=202)
def start_weather_sync(
    project_id: uuid.UUID,
    response: Response,
    auth: CsrfAuth,
    db: DbSession,
    settings: AppSettings,
    provider: WeatherProviderDep,
) -> WeatherSyncOut:
    """Queue a Weather Sync, or return the active one without using rate limit budget."""
    project = get_owned_project(db, project_id, auth.user.id)
    if provider is None:
        raise HTTPException(status_code=409, detail="Weather provider is not configured")

    active = _active_sync(db, project.id)
    if active is not None:
        response.status_code = 200
        return _sync_to_out(active)

    check_rate_limit(
        db,
        bucket_key=f"weather_sync:{auth.user.id}",
        limit=settings.rate_limit_weather_sync_max,
        window_seconds=settings.rate_limit_weather_sync_window_s,
    )
    job = WeatherSyncJob(
        id=uuid.uuid4(),
        project_id=project.id,
        owner_user_id=auth.user.id,
        created_at=datetime.now(UTC),
    )
    db.add(job)
    write_audit_event(
        db,
        user_id=auth.user.id,
        project_id=project.id,
        event_type="weather_sync.started",
        metadata={"weather_sync_id": str(job.id)},
    )
    try:
        db.commit()
    except IntegrityError:
        # A concurrent request queued the one allowed active sync first.
        db.rollback()
        active = _active_sync(db, project.id)
        if active is None:
            raise
        response.status_code = 200
        return _sync_to_out(active)
    db.refresh(job)
    return _sync_to_out(job)


@router.get("/weather-sync", response_model=WeatherSyncStateOut)
def get_latest_weather_sync(
    project_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
    provider: WeatherProviderDep,
) -> WeatherSyncStateOut:
    """Return the newest sync of the project and whether the provider is configured."""
    project = get_owned_project(db, project_id, auth.user.id)
    latest = db.scalar(
        select(WeatherSyncJob)
        .where(WeatherSyncJob.project_id == project.id)
        .order_by(WeatherSyncJob.created_at.desc(), WeatherSyncJob.id.desc())
        .limit(1)
    )
    return WeatherSyncStateOut(
        weather_available=provider is not None,
        sync=_sync_to_out(latest) if latest is not None else None,
    )


@router.get("/weather", response_model=ActivityWeatherOut)
def get_activity_weather(
    project_id: uuid.UUID,
    auth: CurrentAuth,
    db: DbSession,
) -> ActivityWeatherOut:
    """Return the stored hourly weather of every stage; never reads Silver telemetry."""
    project = get_owned_project(db, project_id, auth.user.id)
    stages = get_project_stages(db, project.id)
    resolved = load_stage_weather(db, stages)
    return ActivityWeatherOut(
        project_id=project.id,
        stages=[
            StageWeatherOut(
                stage_id=item.stage.id,
                state=item.state,
                skip_reason=item.skip_reason,
                samples=[
                    WeatherSampleOut(
                        hour_utc=ensure_utc(row.hour_utc),
                        temperature_c=row.temperature_c,
                        wind_speed_kmh=row.wind_speed_kmh,
                        wind_direction_deg=row.wind_direction_deg,
                        precipitation_mm=row.precipitation_mm,
                        condition=row.condition,
                        icon=row.icon,
                        provider=row.provider,
                    )
                    for row in item.rows
                ],
            )
            for item in resolved
        ],
    )
