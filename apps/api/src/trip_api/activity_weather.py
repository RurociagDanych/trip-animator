"""Activity Weather of a project as served to clients and pinned to render jobs."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_telemetry import ACTIVITY_WEATHER_PIN_KEY, RenderSpecV2, spec_uses_weather_metric

from trip_api.db import Stage, WeatherCache, WeatherSyncJob
from trip_api.deps import ensure_utc
from trip_api.schemas import ActivityWeatherOut, StageWeatherOut, WeatherSampleOut
from trip_api.weather_sync import ACTIVE_STATUSES, load_stage_weather

# About 1.2 MB of JSON (about 240 bytes per sample), far above a multi-week trip of hourly
# samples.
MAX_PINNED_WEATHER_SAMPLES = 5000
WEATHER_STILL_FETCHING = "Weather is still being fetched; try again when the Weather Sync finishes"


def _is_empty(row: WeatherCache) -> bool:
    return (
        row.temperature_c,
        row.wind_speed_kmh,
        row.wind_direction_deg,
        row.precipitation_mm,
        row.condition,
        row.icon,
    ) == (None,) * 6


def build_activity_weather(
    db: Session, project_id: uuid.UUID, stages: Sequence[Stage]
) -> ActivityWeatherOut:
    """Return the stored hourly weather of the stages; never reads Silver or calls the provider.

    Empty rows (an hour the provider did not return) are left out, so the client finds a
    gap and shows no value for that hour.
    """
    return ActivityWeatherOut(
        project_id=project_id,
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
                    if not _is_empty(row)
                ],
            )
            for item in load_stage_weather(db, stages)
        ],
    )


def resolve_weather_pin(
    db: Session,
    project_id: uuid.UUID,
    stages: Sequence[Stage],
    spec: RenderSpecV2,
    *,
    enforce_cap: bool = False,
) -> dict[str, object] | None:
    """Return the weather to pin to a render of `spec`, or None when no panel shows weather.

    With `enforce_cap`, raises 422 when the weather holds more than MAX_PINNED_WEATHER_SAMPLES.
    """
    if not spec_uses_weather_metric(spec):
        return None
    weather = build_activity_weather(db, project_id, stages)
    if enforce_cap and sum(len(stage.samples) for stage in weather.stages) > (
        MAX_PINNED_WEATHER_SAMPLES
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Weather covers more than {MAX_PINNED_WEATHER_SAMPLES} hourly samples, "
                "which is too many for a Server Render (use Local Export or a shorter trip)"
            ),
        )
    return weather.model_dump(mode="json")


def spec_json_with_weather_pin(
    spec_json: dict[str, object], pin: dict[str, object] | None
) -> dict[str, object]:
    """Return the stored render spec with the weather pin, replacing anything a client sent."""
    stored = {k: v for k, v in spec_json.items() if k != ACTIVITY_WEATHER_PIN_KEY}
    if pin is not None:
        stored[ACTIVITY_WEATHER_PIN_KEY] = pin
    return stored


def reject_enqueue_during_weather_sync(db: Session, project_id: uuid.UUID) -> None:
    """Raise 409 when the project's Weather Sync is queued or running.

    A film enqueued now would freeze the hours delivered so far.
    """
    active = db.scalar(
        select(WeatherSyncJob.id)
        .where(WeatherSyncJob.project_id == project_id, WeatherSyncJob.status.in_(ACTIVE_STATUSES))
        .limit(1)
    )
    if active is not None:
        raise HTTPException(status_code=409, detail=WEATHER_STILL_FETCHING)
