"""Activity Weather of a project as served to clients and pinned to render jobs."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.orm import Session
from trip_telemetry import ACTIVITY_WEATHER_PIN_KEY, RenderSpecV2, spec_uses_weather_metric

from trip_api.db import Stage
from trip_api.deps import ensure_utc
from trip_api.schemas import ActivityWeatherOut, StageWeatherOut, WeatherSampleOut
from trip_api.weather_sync import load_stage_weather


def build_activity_weather(
    db: Session, project_id: uuid.UUID, stages: Sequence[Stage]
) -> ActivityWeatherOut:
    """Return the stored hourly weather of the stages; never reads Silver or calls the provider."""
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
                ],
            )
            for item in load_stage_weather(db, stages)
        ],
    )


def resolve_weather_pin(
    db: Session, project_id: uuid.UUID, stages: Sequence[Stage], spec: RenderSpecV2
) -> dict[str, object] | None:
    """Return the weather to pin to a render of `spec`, or None when no panel shows weather."""
    if not spec_uses_weather_metric(spec):
        return None
    return build_activity_weather(db, project_id, stages).model_dump(mode="json")


def spec_json_with_weather_pin(
    spec_json: dict[str, object], pin: dict[str, object] | None
) -> dict[str, object]:
    """Return the stored render spec with the weather pin, replacing anything a client sent."""
    stored = {k: v for k, v in spec_json.items() if k != ACTIVITY_WEATHER_PIN_KEY}
    if pin is not None:
        stored[ACTIVITY_WEATHER_PIN_KEY] = pin
    return stored
