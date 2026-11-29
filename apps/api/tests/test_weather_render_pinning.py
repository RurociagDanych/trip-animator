from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import update
from test_postgres_concurrency import (  # noqa: F401  # registers isolated PostgreSQL fixtures
    pg_app_factory,
    pg_temp_db_url,
)
from trip_api.db import RenderJob, WeatherCache
from trip_api.deps import get_weather_provider
from trip_api.remote_renders import process_remote_renders_once
from trip_api.routers.renders import _compute_content_hash
from trip_api.services import render_job_to_out
from trip_telemetry import RenderSpecV2
from weather_support import FakeProvider, World, make_gpx

if TYPE_CHECKING:
    from conftest import AppHarness

_START = datetime(2026, 6, 19, 8, 20, tzinfo=UTC)
_WEATHER_SPEC: dict[str, Any] = {
    "statistics_panels": [{"metrics": ["speed", "weather-temperature"]}]
}
_PLAIN_SPEC: dict[str, Any] = {"statistics_panels": [{"metrics": ["speed", "elevation"]}]}
_GOLDEN_PLAIN_HASH = "0086136b4c5a4fc978b9aaa1e35c3cda34ad88b0cabf231cf5f08be7425ba0e3"


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def api_harness(request: pytest.FixtureRequest, harness: AppHarness) -> AppHarness:
    if request.param == "sqlite":
        return harness
    factory = request.getfixturevalue("pg_app_factory")
    app, settings, engine, sessions, store = factory()
    return type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)


def _synced_world(harness: AppHarness) -> tuple[World, uuid.UUID]:
    fake = FakeProvider()
    harness.app.dependency_overrides[get_weather_provider] = lambda: fake
    world = World(harness)
    stage_id = world.add_stage(make_gpx(_START, 3))
    assert (
        world.client.post(
            f"/api/v1/projects/{world.project_id}/weather-sync", headers=world.headers
        ).status_code
        == 202
    )
    world.run(fake)
    return world, stage_id


def _enqueue(world: World, spec: dict[str, Any], key: str) -> dict[str, Any]:
    response = world.client.post(
        f"/api/v1/projects/{world.project_id}/renders",
        json=spec,
        headers={**world.headers, "Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return dict(response.json())


def _quote(world: World, spec: dict[str, Any]) -> dict[str, Any]:
    response = world.client.post(f"/api/v1/projects/{world.project_id}/renders/quote", json=spec)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _job(harness: AppHarness, job_id: str) -> RenderJob:
    with harness.session_factory() as db:
        job = db.get(RenderJob, uuid.UUID(job_id))
        assert job is not None
        return job


def _finish(harness: AppHarness, job_id: str) -> None:
    with harness.session_factory() as db:
        job = db.get(RenderJob, uuid.UUID(job_id))
        assert job is not None
        key = f"outputs/{job.id}.mp4"
        harness.store.put_bytes(key, b"fake-mp4-bytes")
        job.status = "succeeded"
        job.progress_pct = 100
        job.output_object_key = key
        db.commit()


def _change_cached_temperature(harness: AppHarness, value: float) -> None:
    with harness.session_factory() as db:
        db.execute(update(WeatherCache).values(temperature_c=value))
        db.commit()


def test_enqueue_with_a_weather_panel_pins_the_stage_weather(api_harness: AppHarness) -> None:
    world, stage_id = _synced_world(api_harness)

    queued = _enqueue(world, _WEATHER_SPEC, "wx-pin-0000001")

    pin = _job(api_harness, queued["id"]).spec_json["activity_weather_pin"]
    assert isinstance(pin, dict)
    assert pin["project_id"] == str(world.project_id)
    assert [s["stage_id"] for s in pin["stages"]] == [str(stage_id)]
    stage = pin["stages"][0]
    assert stage["state"] == "ready"
    assert [s["hour_utc"] for s in stage["samples"]] == [
        "2026-06-19T08:00:00Z",
        "2026-06-19T09:00:00Z",
        "2026-06-19T10:00:00Z",
        "2026-06-19T11:00:00Z",
    ]
    assert stage["samples"][0]["temperature_c"] == 8.5
    assert stage["samples"][0]["icon"] == "clear-day"


def test_enqueue_without_a_weather_metric_stores_no_weather(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)

    queued = _enqueue(world, _PLAIN_SPEC, "wx-plain-000001")

    assert "activity_weather_pin" not in _job(api_harness, queued["id"]).spec_json


def test_enqueue_never_calls_the_provider_or_reads_silver(api_harness: AppHarness) -> None:
    fake = FakeProvider()
    world, _ = _synced_world(api_harness)
    api_harness.app.dependency_overrides[get_weather_provider] = lambda: fake
    for info in list(api_harness.store.iter_objects("silver/")):
        api_harness.store.delete(info.key)

    queued = _enqueue(world, _WEATHER_SPEC, "wx-nosilver-001")

    assert fake.calls == []
    assert "activity_weather_pin" in _job(api_harness, queued["id"]).spec_json


def test_enqueue_before_any_sync_pins_stages_that_need_a_sync(api_harness: AppHarness) -> None:
    world = World(api_harness)
    stage_id = world.add_stage(make_gpx(_START, 3))

    queued = _enqueue(world, _WEATHER_SPEC, "wx-nosync-0001")

    pin = _job(api_harness, queued["id"]).spec_json["activity_weather_pin"]
    assert isinstance(pin, dict)
    assert pin["stages"] == [
        {"stage_id": str(stage_id), "state": "needs_sync", "skip_reason": None, "samples": []}
    ]


def test_a_later_sync_does_not_change_a_queued_film(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)
    queued = _enqueue(world, _WEATHER_SPEC, "wx-frozen-00001")
    before = _job(api_harness, queued["id"]).spec_json["activity_weather_pin"]

    _change_cached_temperature(api_harness, -40.0)

    assert _job(api_harness, queued["id"]).spec_json["activity_weather_pin"] == before


def test_client_supplied_weather_pin_is_not_stored(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)
    forged = {"project_id": "x", "stages": [{"stage_id": "y", "state": "ready", "samples": []}]}

    plain = _enqueue(world, {**_PLAIN_SPEC, "activity_weather_pin": forged}, "wx-forged-00001")
    _finish(api_harness, plain["id"])
    weather = _enqueue(world, {**_WEATHER_SPEC, "activity_weather_pin": forged}, "wx-forged-00002")

    assert "activity_weather_pin" not in _job(api_harness, plain["id"]).spec_json
    stored = _job(api_harness, weather["id"]).spec_json["activity_weather_pin"]
    assert isinstance(stored, dict)
    assert stored["project_id"] == str(world.project_id)


def test_job_output_does_not_expose_the_weather_pin(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)
    queued = _enqueue(world, _WEATHER_SPEC, "wx-hidden-00001")

    assert "activity_weather_pin" not in queued["spec"]
    assert "activity_weather_pin" not in render_job_to_out(_job(api_harness, queued["id"])).spec
    fetched = world.client.get(f"/api/v1/renders/{queued['id']}").json()
    assert "activity_weather_pin" not in fetched["spec"]


def test_hash_of_a_spec_without_weather_metrics_is_unchanged() -> None:
    stage = SimpleNamespace(
        id=uuid.UUID(int=1),
        silver_object_key="silver/p/s.parquet",
        etl_version=3,
        bronze_sha256="ab",
        trim_start_s=None,
        trim_end_s=12.5,
        day_index=1,
        stage_order=0,
        activity_type="ride",
        name="Day 1",
    )
    spec = RenderSpecV2()
    weather = {"project_id": "p", "stages": []}

    assert _compute_content_hash(spec, [stage], []) == _GOLDEN_PLAIN_HASH  # type: ignore[arg-type]
    assert (
        _compute_content_hash(spec, [stage], [], activity_weather=weather)  # type: ignore[arg-type]
        == _GOLDEN_PLAIN_HASH
    )


def test_content_hash_follows_the_pinned_weather_when_a_panel_uses_it(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    first = _enqueue(world, _WEATHER_SPEC, "wx-hash-0000001")
    _finish(api_harness, first["id"])
    assert _quote(world, _WEATHER_SPEC)["cached"] is True
    assert _enqueue(world, _WEATHER_SPEC, "wx-hash-0000002")["status"] == "succeeded"

    _change_cached_temperature(api_harness, 30.0)

    assert _quote(world, _WEATHER_SPEC)["cached"] is False
    fresh = _enqueue(world, _WEATHER_SPEC, "wx-hash-0000003")
    assert fresh["status"] == "queued"
    pin = _job(api_harness, fresh["id"]).spec_json["activity_weather_pin"]
    assert isinstance(pin, dict)
    assert pin["stages"][0]["samples"][0]["temperature_c"] == 30.0


def test_cached_render_without_weather_metrics_survives_a_weather_change(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    first = _enqueue(world, _PLAIN_SPEC, "wx-keep-00000001")
    _finish(api_harness, first["id"])

    _change_cached_temperature(api_harness, 30.0)

    assert _quote(world, _PLAIN_SPEC)["cached"] is True
    assert _enqueue(world, _PLAIN_SPEC, "wx-keep-00000002")["status"] == "succeeded"


def test_remote_bundle_manifest_carries_the_pinned_weather(make_harness: Any) -> None:
    from test_remote_render_backend import _FakeRemoteBackend
    from trip_api.main import create_app

    backend = _FakeRemoteBackend()
    h: AppHarness = make_harness(
        render_backend="aws_sfn_lambda",
        render_aws_state_machine_arn="arn:aws:states:eu-central-1:123456789012:stateMachine:trip",
        render_aws_staging_bucket="trip-staging",
        render_remote_dispatch_interval_s=0.0,
    )
    h.app = create_app(
        h.settings,
        engine=h.engine,
        session_factory=h.session_factory,
        object_store=h.store,
        render_backend=backend,
    )
    world, stage_id = _synced_world(h)
    _enqueue(world, _WEATHER_SPEC, "wx-remote-000001")

    report = process_remote_renders_once(h.session_factory, h.store, h.settings, backend)

    assert report.dispatched == 1
    weather = backend.submitted[0].bundle.manifest.activity_weather
    assert weather is not None
    assert [s.stage_id for s in weather.stages] == [str(stage_id)]
    assert weather.stages[0].samples[0].temperature_c == 8.5
