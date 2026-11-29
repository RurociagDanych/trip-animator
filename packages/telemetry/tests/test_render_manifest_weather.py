from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from trip_telemetry import (
    ACTIVITY_WEATHER_PIN_KEY,
    ManifestActivityWeather,
    RenderManifest,
    RenderSpecV2,
    StageRecord,
    build_render_bundle,
    build_silver_dataframe,
    parse_gpx_bytes,
    spec_uses_weather_metric,
    write_silver_parquet,
)

_GPX = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><name>T</name><trkseg>
    <trkpt lat="0.1000" lon="0.2000"><ele>10</ele><time>2000-01-01T08:00:00Z</time></trkpt>
    <trkpt lat="0.1050" lon="0.2050"><ele>20</ele><time>2000-01-01T08:05:00Z</time></trkpt>
    <trkpt lat="0.1100" lon="0.2100"><ele>30</ele><time>2000-01-01T08:10:00Z</time></trkpt>
  </trkseg></trk>
</gpx>
"""

_WEATHER_SPEC: dict[str, object] = {
    "statistics_panels": [{"metrics": ["speed", "weather-temperature"]}]
}


class _Store:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self._blobs = blobs

    def get_bytes(self, key: str) -> bytes:
        return self._blobs[key]


def _pin(stage_id: uuid.UUID) -> dict[str, object]:
    return {
        "project_id": str(uuid.uuid4()),
        "stages": [
            {
                "stage_id": str(stage_id),
                "state": "ready",
                "skip_reason": None,
                "samples": [
                    {
                        "hour_utc": "2000-01-01T08:00:00Z",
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


@pytest.fixture
def stage_and_store(tmp_path: Path) -> tuple[StageRecord, _Store]:
    project_id, stage_id = uuid.uuid4(), uuid.uuid4()
    df, summary = build_silver_dataframe(
        parse_gpx_bytes(_GPX), trip_id=str(project_id), stage_id=str(stage_id)
    )
    parquet = write_silver_parquet(df, tmp_path / "s.parquet")
    key = f"silver/{project_id}/{stage_id}.parquet"
    stage = StageRecord(
        id=stage_id,
        project_id=project_id,
        name="Day 1",
        stage_order=0,
        day_index=1,
        trim_start_s=None,
        trim_end_s=None,
        silver_object_key=key,
        distance_m=summary.distance_m,
        elevation_gain_m=summary.elevation_gain_m,
        moving_seconds=summary.moving_seconds,
        elapsed_seconds=summary.elapsed_seconds,
        has_timestamps=True,
    )
    return stage, _Store({key: parquet.read_bytes()})


def _manifest(stage: StageRecord, store: _Store, spec_extra: dict[str, object]) -> RenderManifest:
    return build_render_bundle(
        job_id=uuid.uuid4(),
        project_id=stage.project_id,
        project_title="Weather",
        spec_json={"resolution": "1280x720", "duration_seconds": 5.0, **spec_extra},
        stages=[stage],
        store=store,
    ).manifest


def test_manifest_carries_the_pinned_weather_and_survives_a_json_round_trip(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    pin = _pin(stage.id)
    manifest = _manifest(stage, store, {**_WEATHER_SPEC, ACTIVITY_WEATHER_PIN_KEY: pin})

    assert manifest.activity_weather == ManifestActivityWeather.model_validate(pin)
    again = RenderManifest.model_validate_json(manifest.model_dump_json())
    assert again.activity_weather == manifest.activity_weather
    dumped = manifest.model_dump(mode="json")["activity_weather"]
    assert dumped["stages"][0]["samples"][0]["hour_utc"] == "2000-01-01T08:00:00Z"
    assert dumped["stages"][0]["samples"][0]["temperature_c"] == 8.5


def test_manifest_without_a_pin_has_no_weather(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    assert _manifest(stage, store, _WEATHER_SPEC).activity_weather is None


def test_manifest_ignores_a_pin_when_no_panel_shows_a_weather_metric(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    manifest = _manifest(stage, store, {ACTIVITY_WEATHER_PIN_KEY: _pin(stage.id)})
    assert manifest.activity_weather is None


def test_manifest_spec_does_not_expose_the_pin_key(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    manifest = _manifest(stage, store, {**_WEATHER_SPEC, ACTIVITY_WEATHER_PIN_KEY: _pin(stage.id)})
    assert ACTIVITY_WEATHER_PIN_KEY not in manifest.model_dump(mode="json")["spec"]


def test_manifest_without_the_weather_field_still_loads(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    raw = _manifest(stage, store, {}).model_dump(mode="json")
    raw.pop("activity_weather")
    assert RenderManifest.model_validate(raw).activity_weather is None


def test_malformed_pin_is_dropped_instead_of_failing_the_render(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    manifest = _manifest(
        stage, store, {**_WEATHER_SPEC, ACTIVITY_WEATHER_PIN_KEY: {"stages": "nope"}}
    )
    assert manifest.activity_weather is None


@pytest.mark.parametrize(
    ("panels", "expected"),
    [
        ([{"metrics": ["speed"]}], False),
        ([{"metrics": ["speed", "weather-wind"]}], True),
        ([{"metrics": ["speed"]}, {"position": "bottom", "metrics": ["weather-conditions"]}], True),
        ([{"enabled": False, "metrics": ["weather-wind"]}], False),
        (
            [
                {"metrics": ["speed"]},
                {"position": "bottom", "enabled": False, "metrics": ["weather-wind"]},
            ],
            False,
        ),
        (
            [
                {"enabled": False, "metrics": ["weather-wind"]},
                {"position": "bottom", "metrics": ["weather-wind"]},
            ],
            True,
        ),
    ],
)
def test_spec_uses_weather_metric_checks_every_panel(
    panels: list[dict[str, object]], expected: bool
) -> None:
    spec = RenderSpecV2.model_validate({"statistics_panels": panels})
    assert spec_uses_weather_metric(spec) is expected
