from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select, update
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
_GOLDEN_PLAIN_HASH = "92fdf6b9f748ff360dd6679d07dc2bab57c671001f7256424affe6b67f1f046b"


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


def test_content_hash_ignores_the_stage_state_and_follows_the_samples() -> None:
    spec = RenderSpecV2.model_validate(_WEATHER_SPEC)
    sample = {"hour_utc": "2026-06-19T09:00:00Z", "temperature_c": 9.5, "provider": "t"}

    def pin(state: str, temperature: float = 9.5) -> dict[str, Any]:
        stage = {"stage_id": "s1", "state": state, "skip_reason": None}
        return {
            "project_id": "p",
            "stages": [{**stage, "samples": [{**sample, "temperature_c": temperature}]}],
        }

    ready = _compute_content_hash(spec, [], [], activity_weather=pin("ready"))
    assert _compute_content_hash(spec, [], [], activity_weather=pin("needs_sync")) == ready
    assert _compute_content_hash(spec, [], [], activity_weather=pin("ready", 30.0)) != ready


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


_DISABLED_WEATHER_SPEC: dict[str, Any] = {
    "statistics_panels": [
        {"position": "top", "metrics": ["speed"]},
        {"position": "bottom", "enabled": False, "metrics": ["weather-wind"]},
    ]
}
_STILL_FETCHING = "Weather is still being fetched; try again when the Weather Sync finishes"


def _post_render(world: World, spec: dict[str, Any], key: str) -> Any:
    return world.client.post(
        f"/api/v1/projects/{world.project_id}/renders",
        json=spec,
        headers={**world.headers, "Idempotency-Key": key},
    )


def test_disabled_weather_panel_pins_no_weather_and_keeps_the_hash(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    first = _enqueue(world, _DISABLED_WEATHER_SPEC, "wx-off-00000001")
    _finish(api_harness, first["id"])

    _change_cached_temperature(api_harness, 30.0)

    assert "activity_weather_pin" not in _job(api_harness, first["id"]).spec_json
    assert _quote(world, _DISABLED_WEATHER_SPEC)["cached"] is True
    assert _enqueue(world, _DISABLED_WEATHER_SPEC, "wx-off-00000002")["status"] == "succeeded"


def test_enqueue_is_rejected_while_a_weather_sync_is_active(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)
    world.queue_sync()

    response = _post_render(world, _WEATHER_SPEC, "wx-active-00001")

    assert response.status_code == 409
    assert response.json()["detail"] == _STILL_FETCHING


def test_quote_stays_allowed_while_a_weather_sync_is_active(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)
    world.queue_sync()

    assert _quote(world, _WEATHER_SPEC)["cached"] is False


def test_active_weather_sync_does_not_block_specs_that_show_no_weather(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    world.queue_sync()

    plain = _enqueue(world, _PLAIN_SPEC, "wx-active-00002")
    _finish(api_harness, plain["id"])
    disabled = _enqueue(world, _DISABLED_WEATHER_SPEC, "wx-active-00003")

    assert plain["status"] == "queued"
    assert disabled["status"] == "queued"


def test_enqueue_is_allowed_again_once_the_weather_sync_finished(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    sync_id = world.queue_sync()
    assert _post_render(world, _WEATHER_SPEC, "wx-active-00004").status_code == 409

    world.run(FakeProvider())

    assert world.job(sync_id).status == "succeeded"
    assert _post_render(world, _WEATHER_SPEC, "wx-active-00005").status_code == 202


def test_pinned_weather_cap_is_5000_hourly_samples() -> None:
    from trip_api.activity_weather import MAX_PINNED_WEATHER_SAMPLES

    assert MAX_PINNED_WEATHER_SAMPLES == 5000


def test_enqueue_above_the_pinned_weather_cap_is_rejected(
    api_harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _ = _synced_world(api_harness)
    monkeypatch.setattr("trip_api.activity_weather.MAX_PINNED_WEATHER_SAMPLES", 3)

    response = _post_render(world, _WEATHER_SPEC, "wx-cap-00000001")

    assert response.status_code == 422
    assert "5000" not in response.json()["detail"]
    assert "weather" in response.json()["detail"].lower()
    assert _quote(world, _WEATHER_SPEC)["cached"] is False


def test_enqueue_at_the_pinned_weather_cap_is_accepted(
    api_harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _ = _synced_world(api_harness)
    monkeypatch.setattr("trip_api.activity_weather.MAX_PINNED_WEATHER_SAMPLES", 4)

    assert _post_render(world, _WEATHER_SPEC, "wx-cap-00000002").status_code == 202


def test_client_supplied_weather_pin_is_not_stored_by_project_update_or_quote(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    forged = {"project_id": "x", "stages": []}
    detail = world.client.get(f"/api/v1/projects/{world.project_id}").json()

    patched = world.client.patch(
        f"/api/v1/projects/{world.project_id}",
        json={
            "revision": detail["revision"],
            "settings": {**_WEATHER_SPEC, "activity_weather_pin": forged},
        },
        headers=world.headers,
    )
    quote = world.client.post(
        f"/api/v1/projects/{world.project_id}/renders/quote",
        json={**_WEATHER_SPEC, "activity_weather_pin": forged},
    )

    assert patched.status_code == 200, patched.text
    assert "activity_weather_pin" not in patched.json()["settings"]
    with api_harness.session_factory() as db:
        from trip_api.db import Project

        project = db.get(Project, world.project_id)
        assert project is not None
        assert "activity_weather_pin" not in project.settings_json
    assert quote.status_code == 200, quote.text
    assert "activity_weather_pin" not in quote.text


def test_pin_is_hidden_in_the_render_list_and_the_event_stream(api_harness: AppHarness) -> None:
    world, _ = _synced_world(api_harness)
    queued = _enqueue(world, _WEATHER_SPEC, "wx-hidden-00002")
    _finish(api_harness, queued["id"])

    listed = world.client.get(f"/api/v1/projects/{world.project_id}/renders")
    with world.client.stream("GET", f"/api/v1/renders/{queued['id']}/events") as sse:
        body = "".join(sse.iter_text())

    assert listed.status_code == 200
    assert [job["id"] for job in listed.json()] == [queued["id"]]
    assert "activity_weather_pin" not in listed.text
    assert '"status": "succeeded"' in body
    assert "activity_weather_pin" not in body


def test_pin_lists_stages_in_project_order_with_hours_ascending(api_harness: AppHarness) -> None:
    fake = FakeProvider()
    api_harness.app.dependency_overrides[get_weather_provider] = lambda: fake
    world = World(api_harness)
    first = world.add_stage(make_gpx(_START, 3))
    second = world.add_stage(make_gpx(_START.replace(day=20), 2))
    world.client.post(f"/api/v1/projects/{world.project_id}/weather-sync", headers=world.headers)
    world.run(fake)

    queued = _enqueue(world, _WEATHER_SPEC, "wx-order-0000001")

    pin = _job(api_harness, queued["id"]).spec_json["activity_weather_pin"]
    assert isinstance(pin, dict)
    assert [s["stage_id"] for s in pin["stages"]] == [str(first), str(second)]
    for stage in pin["stages"]:
        hours = [s["hour_utc"] for s in stage["samples"]]
        assert hours == sorted(hours)
        assert len(hours) > 0


def test_replayed_idempotency_key_returns_the_original_job_after_a_weather_change(
    api_harness: AppHarness,
) -> None:
    world, _ = _synced_world(api_harness)
    first = _enqueue(world, _WEATHER_SPEC, "wx-replay-000001")
    pin = _job(api_harness, first["id"]).spec_json["activity_weather_pin"]

    _change_cached_temperature(api_harness, -40.0)
    replay = _post_render(world, _WEATHER_SPEC, "wx-replay-000001")

    assert replay.status_code == 202
    assert replay.json()["id"] == first["id"]
    assert _job(api_harness, first["id"]).spec_json["activity_weather_pin"] == pin


def test_manifest_weather_models_cover_every_field_of_the_api_schema() -> None:
    from trip_api.schemas import ActivityWeatherOut, StageWeatherOut, WeatherSampleOut
    from trip_telemetry import ManifestActivityWeather, ManifestStageWeather, ManifestWeatherSample

    pairs = [
        (ActivityWeatherOut, ManifestActivityWeather),
        (StageWeatherOut, ManifestStageWeather),
        (WeatherSampleOut, ManifestWeatherSample),
    ]
    for api_model, manifest_model in pairs:
        assert set(api_model.model_fields) == set(manifest_model.model_fields)
        api_states = api_model.model_json_schema()["properties"].get("state")
        manifest_states = manifest_model.model_json_schema()["properties"].get("state")
        assert api_states == manifest_states


def test_sync_started_while_the_weather_is_read_rejects_the_enqueue(
    api_harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import trip_api.activity_weather as activity_weather

    world, _ = _synced_world(api_harness)
    real = activity_weather.load_stage_weather

    def load_while_a_sync_starts(*args: Any, **kwargs: Any) -> Any:
        world.queue_sync()
        return real(*args, **kwargs)

    monkeypatch.setattr(activity_weather, "load_stage_weather", load_while_a_sync_starts)

    response = _post_render(world, _WEATHER_SPEC, "wx-race-0000001")

    assert response.status_code == 409
    with api_harness.session_factory() as db:
        assert db.scalars(select(RenderJob)).all() == []
