from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from trip_api.db import WeatherCache, WeatherSyncJob
from trip_api.weather_provider import WEATHER_METHOD_TAG, WeatherRecord
from trip_api.weather_sync import process_pending_weather_syncs

if TYPE_CHECKING:
    from conftest import AppHarness


def make_gpx(
    start: datetime | None,
    count: int,
    *,
    step_min: int = 60,
    lat0: float = 47.0,
    lon0: float = 8.0,
    dlat: float = 0.1,
) -> bytes:
    points = []
    for i in range(count):
        stamp = (
            f"<time>{(start + timedelta(minutes=step_min * i)):%Y-%m-%dT%H:%M:%SZ}</time>"
            if start is not None
            else ""
        )
        points.append(
            f'<trkpt lat="{lat0 + dlat * i:.5f}" lon="{lon0:.5f}"><ele>500</ele>{stamp}</trkpt>'
        )
    body = "".join(points)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><name>Weather stage</name><trkseg>{body}</trkseg></trk></gpx>"
    ).encode()


@dataclass
class FakeProvider:
    cache_tag: str = WEATHER_METHOD_TAG
    errors: dict[int, Exception] = field(default_factory=dict)
    on_call: Callable[[int], None] | None = None
    calls: list[tuple[float, float, date]] = field(default_factory=list)

    def fetch_day(self, lat: float, lon: float, day: date) -> dict[datetime, WeatherRecord]:
        self.calls.append((lat, lon, day))
        number = len(self.calls)
        if self.on_call is not None:
            self.on_call(number)
        if number in self.errors:
            raise self.errors[number]
        midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
        return {
            midnight + timedelta(hours=hour): WeatherRecord(
                temperature_c=hour + 0.5,
                wind_speed_kmh=12.0,
                wind_direction_deg=270.0,
                precipitation_mm=0.0,
                condition="Clear",
                icon="clear-day",
            )
            for hour in range(24)
        }


class World:
    def __init__(self, harness: AppHarness, email: str = "weather@example.test") -> None:
        self.harness = harness
        self.user = harness.create_user(email)
        self.client, csrf = harness.login_client(email)
        self.headers = {"X-CSRF-Token": csrf}
        self.project_id = uuid.UUID(
            self.client.post(
                "/api/v1/projects", json={"title": "Weather trip"}, headers=self.headers
            ).json()["id"]
        )

    def add_stage(self, gpx: bytes) -> uuid.UUID:
        response = self.client.post(
            f"/api/v1/projects/{self.project_id}/gpx",
            files={"file": ("stage.gpx", gpx, "application/gpx+xml")},
            headers=self.headers,
        )
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["id"])

    def queue_sync(self, **overrides: Any) -> uuid.UUID:
        overrides.setdefault("created_at", datetime.now(UTC))
        with self.harness.session_factory() as db:
            job = WeatherSyncJob(
                project_id=self.project_id, owner_user_id=self.user.id, **overrides
            )
            db.add(job)
            db.commit()
            return job.id

    def run(self, provider: FakeProvider | None, **kwargs: Any) -> dict[str, int]:
        with self.harness.session_factory() as db:
            return process_pending_weather_syncs(db, self.harness.store, provider, **kwargs)

    def job(self, job_id: uuid.UUID) -> WeatherSyncJob:
        with self.harness.session_factory() as db:
            job = db.get(WeatherSyncJob, job_id)
            assert job is not None
            return job

    def cache_count(self) -> int:
        with self.harness.session_factory() as db:
            return int(db.scalar(select(func.count()).select_from(WeatherCache)) or 0)


def cells_of(provider: FakeProvider) -> list[tuple[float, float]]:
    return [(lat, lon) for lat, lon, _ in provider.calls]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def ticking(self, provider: FakeProvider, seconds: float = 1.0) -> FakeProvider:
        provider.on_call = lambda number: setattr(self, "now", self.now + seconds)
        return provider
