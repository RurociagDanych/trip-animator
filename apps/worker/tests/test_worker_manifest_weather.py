from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from test_worker_manifest import _write_stage_parquet
from trip_object_store import LocalObjectStore
from trip_telemetry import ACTIVITY_WEATHER_PIN_KEY, TrackPoint
from trip_worker import StageRecord, build_render_manifest
from trip_worker.manifest import ManifestActivityWeather
from trip_worker.renderer import build_manifest_init_script


def _manifest(tmp_path: Path, spec_json: dict[str, Any]) -> tuple[Any, uuid.UUID]:
    store = LocalObjectStore(tmp_path)
    project_id, stage_id = uuid.uuid4(), uuid.uuid4()
    t0 = datetime(2026, 6, 19, 8, 20, tzinfo=UTC)
    points = [
        TrackPoint(lat=0.1 + 0.01 * i, lon=0.2, ts_utc=t0 + timedelta(minutes=30 * i))
        for i in range(3)
    ]
    key, dist, gain = _write_stage_parquet(
        store, project_id=project_id, stage_id=stage_id, points=points
    )
    stage = StageRecord(
        id=stage_id,
        project_id=project_id,
        name="Day 1",
        stage_order=0,
        day_index=1,
        trim_start_s=None,
        trim_end_s=None,
        silver_object_key=key,
        distance_m=dist,
        elevation_gain_m=gain,
        moving_seconds=3600.0,
        elapsed_seconds=3600.0,
        has_timestamps=True,
    )
    manifest = build_render_manifest(
        job_id=uuid.uuid4(),
        project_id=project_id,
        project_title="Weather",
        spec_json={"duration_seconds": 5.0, **spec_json},
        stages=[stage],
        store=store,
    )
    return manifest, stage_id


def _pin(stage_id: uuid.UUID) -> dict[str, Any]:
    return {
        "project_id": str(uuid.uuid4()),
        "stages": [
            {
                "stage_id": str(stage_id),
                "state": "ready",
                "skip_reason": None,
                "samples": [
                    {
                        "hour_utc": "2026-06-19T08:00:00Z",
                        "temperature_c": 8.5,
                        "wind_speed_kmh": 12.0,
                        "wind_direction_deg": 270.0,
                        "precipitation_mm": 0.0,
                        "condition": "Clear",
                        "icon": "clear-day",
                        "provider": "fake",
                    }
                ],
            }
        ],
    }


def _injected(script: str) -> dict[str, Any]:
    match = re.fullmatch(r"window\.__TRIP_RENDER_MANIFEST__ = JSON\.parse\((.*)\);", script)
    assert match is not None
    return dict(json.loads(json.loads(match.group(1))))


def test_worker_manifest_carries_the_pinned_weather_into_the_render_page(
    tmp_path: Path,
) -> None:
    spec = {"statistics_panels": [{"metrics": ["weather-wind"]}]}
    manifest, _ = _manifest(tmp_path, {**spec, ACTIVITY_WEATHER_PIN_KEY: _pin(uuid.uuid4())})

    assert isinstance(manifest.activity_weather, ManifestActivityWeather)
    injected = _injected(build_manifest_init_script(manifest))
    sample = injected["activity_weather"]["stages"][0]["samples"][0]
    assert sample["hour_utc"] == "2026-06-19T08:00:00Z"
    assert sample["wind_speed_kmh"] == 12.0
    assert ACTIVITY_WEATHER_PIN_KEY not in injected["spec"]


def test_worker_manifest_of_a_film_without_weather_metrics_has_no_weather(
    tmp_path: Path,
) -> None:
    manifest, _ = _manifest(tmp_path / "a", {})
    pinned, _ = _manifest(tmp_path / "b", {ACTIVITY_WEATHER_PIN_KEY: _pin(uuid.uuid4())})

    assert manifest.activity_weather is None
    assert pinned.activity_weather is None
    assert _injected(build_manifest_init_script(pinned))["activity_weather"] is None
