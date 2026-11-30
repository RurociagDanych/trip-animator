from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select
from test_postgres_concurrency import (  # noqa: F401  # registers isolated PostgreSQL fixtures
    pg_app_factory,
    pg_temp_db_url,
)
from trip_api.db import AuditEvent, Stage, WeatherSyncJob
from trip_api.deps import get_weather_provider
from trip_api.weather_provider import WEATHER_METHOD_TAG, WeatherQuotaError, WeatherRecord
from weather_support import FakeProvider, World, make_gpx

if TYPE_CHECKING:
    from conftest import AppHarness

_START = datetime(2026, 6, 19, 8, 20, tzinfo=UTC)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def api_harness(request: pytest.FixtureRequest, harness: AppHarness) -> AppHarness:
    if request.param == "sqlite":
        return harness
    factory = request.getfixturevalue("pg_app_factory")
    app, settings, engine, sessions, store = factory()
    return type(harness)(app, settings, engine, sessions, store, db_path=harness.db_path)


def _available(harness: AppHarness, provider: FakeProvider | None = None) -> FakeProvider:
    fake = provider or FakeProvider()
    harness.app.dependency_overrides[get_weather_provider] = lambda: fake
    return fake


def _start(world: World) -> Any:
    return world.client.post(
        f"/api/v1/projects/{world.project_id}/weather-sync", headers=world.headers
    )


def test_start_queues_a_sync_and_returns_its_progress(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 3))

    response = _start(world)

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["project_id"] == str(world.project_id)
    assert (body["stages_total"], body["stages_done"]) == (0, 0)
    assert body["skipped_stage_ids"] == []
    assert body["error_code"] is None
    with api_harness.session_factory() as db:
        job = db.scalars(select(WeatherSyncJob)).one()
        assert str(job.id) == body["id"]
        assert job.owner_user_id == world.user.id


def test_start_while_a_sync_is_active_returns_the_active_one(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 3))

    first = _start(world)
    second = _start(world)

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    with api_harness.session_factory() as db:
        assert len(db.scalars(select(WeatherSyncJob)).all()) == 1


def test_start_after_a_finished_sync_creates_a_new_one(api_harness: AppHarness) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 2))
    first = _start(world).json()
    world.run(provider)

    second = _start(world)

    assert second.status_code == 202
    assert second.json()["id"] != first["id"]


def test_start_requires_a_configured_provider_key(api_harness: AppHarness) -> None:
    api_harness.app.dependency_overrides[get_weather_provider] = lambda: None
    world = World(api_harness)

    response = _start(world)

    assert response.status_code == 409
    assert "not configured" in response.json()["detail"]
    with api_harness.session_factory() as db:
        assert db.scalars(select(WeatherSyncJob)).all() == []


def test_default_provider_follows_the_api_key_setting(make_harness: Any) -> None:
    keyless = make_harness()
    keyed = make_harness(visual_crossing_api_key="unit-test-key")
    world_without = World(keyless, "a@example.test")
    world_with = World(keyed, "b@example.test")

    assert _start(world_without).status_code == 409
    assert _start(world_with).status_code == 202


def test_start_needs_the_csrf_token(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)

    response = world.client.post(f"/api/v1/projects/{world.project_id}/weather-sync")

    assert response.status_code == 403


def test_endpoints_need_a_session(api_harness: AppHarness) -> None:
    from fastapi.testclient import TestClient

    _available(api_harness)
    world = World(api_harness)
    anonymous = TestClient(api_harness.app)
    base = f"/api/v1/projects/{world.project_id}"

    assert anonymous.post(f"{base}/weather-sync").status_code in (401, 403)
    assert anonymous.get(f"{base}/weather-sync").status_code == 401
    assert anonymous.get(f"{base}/weather").status_code == 401


def test_other_users_get_not_found_for_every_weather_endpoint(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 2))
    _start(world)
    api_harness.create_user("intruder@example.test")
    client, csrf = api_harness.login_client("intruder@example.test")
    base = f"/api/v1/projects/{world.project_id}"

    assert client.post(f"{base}/weather-sync", headers={"X-CSRF-Token": csrf}).status_code == 404
    assert client.get(f"{base}/weather-sync").status_code == 404
    assert client.get(f"{base}/weather").status_code == 404


def test_start_is_rate_limited_per_user(make_harness: Any) -> None:
    harness = make_harness(rate_limit_weather_sync_max=2, rate_limit_weather_sync_window_s=3600)
    provider = _available(harness)
    world = World(harness)
    world.add_stage(make_gpx(_START, 2))

    statuses = []
    for _ in range(3):
        statuses.append(_start(world).status_code)
        world.run(provider)

    assert statuses == [202, 202, 429]


def test_returning_the_active_sync_does_not_use_rate_limit_budget(make_harness: Any) -> None:
    harness = make_harness(rate_limit_weather_sync_max=1, rate_limit_weather_sync_window_s=3600)
    _available(harness)
    world = World(harness)

    assert [_start(world).status_code for _ in range(3)] == [202, 200, 200]


def test_rate_limit_is_not_shared_between_users(make_harness: Any) -> None:
    harness = make_harness(rate_limit_weather_sync_max=1, rate_limit_weather_sync_window_s=3600)
    provider = _available(harness)
    first = World(harness, "first@example.test")
    second = World(harness, "second@example.test")

    assert _start(first).status_code == 202
    first.run(provider)
    assert _start(first).status_code == 429
    assert _start(second).status_code == 202


def test_latest_sync_is_none_until_one_is_started_and_reports_availability(
    api_harness: AppHarness,
) -> None:
    _available(api_harness)
    world = World(api_harness)
    url = f"/api/v1/projects/{world.project_id}/weather-sync"

    empty = world.client.get(url)

    assert empty.status_code == 200
    assert empty.json() == {"weather_available": True, "sync": None}
    api_harness.app.dependency_overrides[get_weather_provider] = lambda: None
    assert world.client.get(url).json()["weather_available"] is False


def test_latest_sync_reports_progress_skipped_stages_and_error_code(
    api_harness: AppHarness,
) -> None:
    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 3, dlat=0.5))
    untimed = world.add_stage(make_gpx(None, 2))
    started = _start(world).json()
    world.run(FakeProvider(errors={3: WeatherQuotaError("quota")}))

    latest = world.client.get(f"/api/v1/projects/{world.project_id}/weather-sync").json()["sync"]

    assert latest["id"] == started["id"]
    assert latest["status"] == "failed"
    assert latest["error_code"] == "quota_exhausted"
    assert (latest["stages_total"], latest["stages_done"]) == (1, 0)
    assert latest["skipped_stage_ids"] == [str(untimed)]
    assert latest["finished_at"] is not None


def test_latest_sync_is_the_newest_one(api_harness: AppHarness) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 2))
    _start(world)
    world.run(provider)
    second = _start(world).json()

    latest = world.client.get(f"/api/v1/projects/{world.project_id}/weather-sync").json()["sync"]

    assert latest["id"] == second["id"]


def test_activity_weather_lists_hourly_cached_values_per_stage(api_harness: AppHarness) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    first = world.add_stage(make_gpx(_START, 3))
    second = world.add_stage(make_gpx(None, 2))
    _start(world)
    world.run(provider)

    response = world.client.get(f"/api/v1/projects/{world.project_id}/weather")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["project_id"] == str(world.project_id)
    by_stage = {s["stage_id"]: s for s in body["stages"]}
    assert list(by_stage) == [str(first), str(second)]
    assert by_stage[str(second)]["samples"] == []
    assert (by_stage[str(second)]["state"], by_stage[str(second)]["skip_reason"]) == (
        "skipped",
        "no_data",
    )
    samples = by_stage[str(first)]["samples"]
    assert [s["hour_utc"] for s in samples] == [
        "2026-06-19T08:00:00Z",
        "2026-06-19T09:00:00Z",
        "2026-06-19T10:00:00Z",
        "2026-06-19T11:00:00Z",
    ]
    assert by_stage[str(first)]["state"] == "ready"
    assert samples[0] == {
        "hour_utc": "2026-06-19T08:00:00Z",
        "temperature_c": 8.5,
        "wind_speed_kmh": 12.0,
        "wind_direction_deg": 270.0,
        "precipitation_mm": 0.0,
        "condition": "Clear",
        "icon": "clear-day",
        "provider": WEATHER_METHOD_TAG,
    }


def test_activity_weather_omits_hours_that_are_not_cached_yet(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)
    stage = world.add_stage(make_gpx(_START, 3, dlat=0.5))
    _start(world)
    world.run(FakeProvider(errors={3: WeatherQuotaError("quota")}))

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    hours = [s["hour_utc"] for s in body["stages"][0]["samples"]]
    assert body["stages"][0]["stage_id"] == str(stage)
    assert hours == ["2026-06-19T08:00:00Z", "2026-06-19T09:00:00Z"]


def test_activity_weather_reuses_cache_filled_by_another_users_sync(
    api_harness: AppHarness,
) -> None:
    provider = _available(api_harness)
    owner = World(api_harness, "owner@example.test")
    owner.add_stage(make_gpx(_START, 3))
    _start(owner)
    owner.run(provider)
    neighbour = World(api_harness, "neighbour@example.test")
    stage = neighbour.add_stage(make_gpx(_START, 3))
    _start(neighbour)
    second = FakeProvider()

    neighbour.run(second)
    body = neighbour.client.get(f"/api/v1/projects/{neighbour.project_id}/weather").json()

    assert second.calls == []
    assert body["stages"][0]["stage_id"] == str(stage)
    assert len(body["stages"][0]["samples"]) == 4


def test_activity_weather_reports_needs_sync_before_the_first_sync(
    api_harness: AppHarness,
) -> None:
    _available(api_harness)
    world = World(api_harness)
    stage = world.add_stage(make_gpx(_START, 3))

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    assert body["stages"] == [
        {"stage_id": str(stage), "state": "needs_sync", "skip_reason": None, "samples": []}
    ]


def test_activity_weather_reports_ready_and_skip_reasons_per_stage(
    api_harness: AppHarness,
) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    ready = world.add_stage(make_gpx(_START, 3))
    untimed = world.add_stage(make_gpx(None, 2))
    too_long = world.add_stage(make_gpx(_START, 2, step_min=60 * 24 * 15))
    _start(world)
    world.run(provider)

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    states = {s["stage_id"]: (s["state"], s["skip_reason"]) for s in body["stages"]}
    assert states == {
        str(ready): ("ready", None),
        str(untimed): ("skipped", "no_data"),
        str(too_long): ("skipped", "too_long"),
    }


def test_activity_weather_reports_needs_sync_after_the_trim_changed(
    api_harness: AppHarness,
) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    stage_id = world.add_stage(make_gpx(_START, 3))
    _start(world)
    world.run(provider)
    with api_harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.trim_start_s = 600.0
        db.commit()

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    assert body["stages"][0]["state"] == "needs_sync"
    assert body["stages"][0]["samples"] == []


def test_activity_weather_does_not_read_silver_and_survives_a_missing_object(
    api_harness: AppHarness,
) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    stage_id = world.add_stage(make_gpx(_START, 3))
    other = world.add_stage(make_gpx(_START, 2, lat0=48.0))
    _start(world)
    world.run(provider)
    with api_harness.session_factory() as db:
        for sid in (stage_id, other):
            stage = db.get(Stage, sid)
            assert stage is not None
            api_harness.store.delete(stage.silver_object_key)

    response = world.client.get(f"/api/v1/projects/{world.project_id}/weather")

    assert response.status_code == 200
    assert [len(s["samples"]) for s in response.json()["stages"]] == [4, 3]


def test_activity_weather_shows_an_unreadable_stage_as_skipped(api_harness: AppHarness) -> None:
    provider = _available(api_harness)
    world = World(api_harness)
    good = world.add_stage(make_gpx(_START, 2))
    broken = world.add_stage(make_gpx(_START, 2, lat0=48.0))
    with api_harness.session_factory() as db:
        stage = db.get(Stage, broken)
        assert stage is not None
        api_harness.store.delete(stage.silver_object_key)
    _start(world)
    world.run(provider)

    response = world.client.get(f"/api/v1/projects/{world.project_id}/weather")

    assert response.status_code == 200
    states = {s["stage_id"]: (s["state"], s["skip_reason"]) for s in response.json()["stages"]}
    assert states == {str(good): ("ready", None), str(broken): ("skipped", "unreadable")}


def test_activity_weather_is_empty_for_a_project_without_stages(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    assert body == {"project_id": str(world.project_id), "stages": []}


def test_weather_endpoints_404_for_an_unknown_project(api_harness: AppHarness) -> None:
    _available(api_harness)
    world = World(api_harness)
    missing = uuid.uuid4()

    assert world.client.get(f"/api/v1/projects/{missing}/weather").status_code == 404
    assert world.client.get(f"/api/v1/projects/{missing}/weather-sync").status_code == 404
    assert _start_missing(world, missing).status_code == 404


def _start_missing(world: World, project_id: uuid.UUID) -> Any:
    return world.client.post(f"/api/v1/projects/{project_id}/weather-sync", headers=world.headers)


def test_start_records_an_audit_event_without_the_provider_key(make_harness: Any) -> None:
    harness = make_harness(visual_crossing_api_key="unit-test-secret-key")
    world = World(harness)

    response = _start(world)

    assert "unit-test-secret-key" not in response.text
    with harness.session_factory() as db:
        events = db.scalars(
            select(AuditEvent).where(AuditEvent.event_type == "weather_sync.started")
        ).all()
    assert len(events) == 1
    assert events[0].project_id == world.project_id
    assert events[0].user_id == world.user.id
    assert "unit-test-secret-key" not in str(events[0].metadata_json)


def test_activity_weather_leaves_out_an_hour_the_provider_left_out(
    api_harness: AppHarness,
) -> None:
    class GapProvider(FakeProvider):
        def fetch_day(self, lat: float, lon: float, day: Any) -> Any:
            records = super().fetch_day(lat, lon, day)
            records.pop(datetime(day.year, day.month, day.day, 9, tzinfo=UTC))
            return records

    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 3, dlat=0.01))
    _start(world)
    world.run(GapProvider())

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    samples = {s["hour_utc"]: s for s in body["stages"][0]["samples"]}
    assert body["stages"][0]["state"] == "ready"
    assert sorted(samples) == [
        "2026-06-19T08:00:00Z",
        "2026-06-19T10:00:00Z",
        "2026-06-19T11:00:00Z",
    ]
    assert samples["2026-06-19T10:00:00Z"]["temperature_c"] == 10.5


def test_activity_weather_keeps_a_provider_row_that_has_only_some_values_null(
    api_harness: AppHarness,
) -> None:
    class IconlessProvider(FakeProvider):
        def fetch_day(self, lat: float, lon: float, day: Any) -> Any:
            records = super().fetch_day(lat, lon, day)
            hour = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
            records[hour] = WeatherRecord(5.0, None, None, None, None, None)
            return records

    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 3, dlat=0.01))
    _start(world)
    world.run(IconlessProvider())

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    samples = {s["hour_utc"]: s for s in body["stages"][0]["samples"]}
    assert samples["2026-06-19T09:00:00Z"]["temperature_c"] == 5.0
    assert samples["2026-06-19T09:00:00Z"]["icon"] is None


def test_activity_weather_reports_needs_sync_and_keeps_the_rows_when_ended_hours_are_missing(
    api_harness: AppHarness,
) -> None:
    _available(api_harness)
    world = World(api_harness)
    world.add_stage(make_gpx(_START, 3, dlat=0.5))
    _start(world)
    world.run(FakeProvider(errors={3: WeatherQuotaError("quota")}))

    body = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    assert body["stages"][0]["state"] == "needs_sync"
    assert [s["hour_utc"] for s in body["stages"][0]["samples"]] == [
        "2026-06-19T08:00:00Z",
        "2026-06-19T09:00:00Z",
    ]
