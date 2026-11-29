from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from test_postgres_concurrency import (  # noqa: F401  # registers isolated PostgreSQL fixtures
    pg_app_factory,
    pg_temp_db_url,
)
from trip_api.deps import get_weather_provider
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


def _synced_world(harness: AppHarness) -> World:
    fake = FakeProvider()
    harness.app.dependency_overrides[get_weather_provider] = lambda: fake
    world = World(harness)
    world.add_stage(make_gpx(_START, 3))
    world.client.post(f"/api/v1/projects/{world.project_id}/weather-sync", headers=world.headers)
    world.run(fake)
    return world


def _set_panels(world: World, panels: list[dict[str, object]]) -> None:
    detail = world.client.get(f"/api/v1/projects/{world.project_id}").json()
    response = world.client.patch(
        f"/api/v1/projects/{world.project_id}",
        json={"revision": detail["revision"], "settings": {"statistics_panels": panels}},
        headers=world.headers,
    )
    assert response.status_code == 200, response.text


def _share(world: World, panels: list[dict[str, object]] | None = None) -> str:
    _set_panels(world, panels or [{"metrics": ["speed", "weather-temperature"]}])
    response = world.client.post(
        f"/api/v1/projects/{world.project_id}/share", headers=world.headers
    )
    assert response.status_code == 200, response.text
    return str(response.json()["share_slug"])


def test_share_weather_serves_the_owner_weather_without_a_session(
    api_harness: AppHarness,
) -> None:
    world = _synced_world(api_harness)
    slug = _share(world)
    owner = world.client.get(f"/api/v1/projects/{world.project_id}/weather").json()

    response = TestClient(api_harness.app).get(f"/api/v1/share/{slug}/weather")

    assert response.status_code == 200, response.text
    assert response.json() == owner
    assert len(response.json()["stages"][0]["samples"]) == 4


def test_share_weather_is_not_found_for_an_unknown_slug(api_harness: AppHarness) -> None:
    _synced_world(api_harness)

    response = TestClient(api_harness.app).get("/api/v1/share/not-a-real-slug/weather")

    assert response.status_code == 404


def test_share_weather_follows_the_share_switch(api_harness: AppHarness) -> None:
    world = _synced_world(api_harness)
    slug = _share(world)
    anon = TestClient(api_harness.app)
    assert anon.get(f"/api/v1/share/{slug}/weather").status_code == 200

    world.client.delete(f"/api/v1/projects/{world.project_id}/share", headers=world.headers)

    assert anon.get(f"/api/v1/share/{slug}/weather").status_code == 404


def test_share_weather_is_rate_limited_like_other_share_routes(make_harness: object) -> None:
    harness: AppHarness = make_harness(rate_limit_share_max=2)  # type: ignore[operator]
    world = _synced_world(harness)
    slug = _share(world)
    anon = TestClient(harness.app)

    codes = [anon.get(f"/api/v1/share/{slug}/weather").status_code for _ in range(3)]

    assert codes == [200, 200, 429]


def test_share_weather_never_calls_the_provider(api_harness: AppHarness) -> None:
    fake = FakeProvider()
    world = _synced_world(api_harness)
    api_harness.app.dependency_overrides[get_weather_provider] = lambda: fake
    slug = _share(world)

    TestClient(api_harness.app).get(f"/api/v1/share/{slug}/weather")

    assert fake.calls == []


def test_share_weather_is_not_found_when_no_panel_shows_a_weather_metric(
    api_harness: AppHarness,
) -> None:
    world = _synced_world(api_harness)
    slug = _share(world, [{"metrics": ["speed", "elevation"]}])
    anon = TestClient(api_harness.app)

    response = anon.get(f"/api/v1/share/{slug}/weather")

    assert response.status_code == 404
    assert response.json() == anon.get("/api/v1/share/not-a-real-slug/weather").json()


def test_share_weather_is_not_found_when_the_weather_panel_is_disabled(
    api_harness: AppHarness,
) -> None:
    world = _synced_world(api_harness)
    slug = _share(
        world,
        [
            {"position": "top", "metrics": ["speed"]},
            {"position": "bottom", "enabled": False, "metrics": ["weather-wind"]},
        ],
    )

    assert TestClient(api_harness.app).get(f"/api/v1/share/{slug}/weather").status_code == 404


def test_share_weather_is_served_when_the_second_panel_shows_weather(
    api_harness: AppHarness,
) -> None:
    world = _synced_world(api_harness)
    slug = _share(
        world,
        [
            {"position": "top", "metrics": ["speed"]},
            {"position": "bottom", "metrics": ["weather-wind"]},
        ],
    )

    assert TestClient(api_harness.app).get(f"/api/v1/share/{slug}/weather").status_code == 200
