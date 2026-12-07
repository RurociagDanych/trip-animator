from __future__ import annotations

import math
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from trip_api.services import (
    build_project_highlights,
    get_project_stages,
    materialize_silver_parquet,
    stage_events_cache_key,
)
from trip_object_store import LocalObjectStore, ObjectStream
from trip_telemetry import (
    SummitFeature,
    SummitNames,
    TrackPoint,
    build_silver_dataframe,
    parse_stage_events_parquet_bytes,
    write_silver_parquet,
)
from trip_telemetry.schemas import ParsedTrack

if TYPE_CHECKING:
    from conftest import AppHarness, HarnessFactory

BASE_LAT = 46.0
BASE_LON = 10.0
M_PER_DEG_LAT = 111_194.9


def _gpx(name: str) -> bytes:
    t0 = datetime(2001, 1, 1, 8, 0, 0, tzinfo=UTC)
    pts = "\n".join(
        f'<trkpt lat="{0.1 + i * 0.002:.5f}" lon="{0.2 + i * 0.002:.5f}"><ele>{1000 + i * 25}</ele>'
        f"<time>{(t0 + timedelta(minutes=i)).strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
        for i in range(5)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">\n'
        f"<trk><name>{name}</name><trkseg>\n{pts}\n</trkseg></trk>\n</gpx>"
    ).encode()


def _names(build_id: str | None, name: str = "Colle Esempio") -> SummitNames:
    lat = BASE_LAT + 3600.0 / M_PER_DEG_LAT
    return SummitNames.from_features(
        [SummitFeature(1, name, "pass", lat, BASE_LON, None)], build_id
    )


def _climb_parquet(tmp_path: Path) -> bytes:
    t0 = datetime(2001, 7, 15, 12, 0, 0, tzinfo=UTC)
    pts = [
        TrackPoint(
            lat=BASE_LAT + (i / 39.0) * 3600.0 / M_PER_DEG_LAT,
            lon=BASE_LON,
            elev_m=1000.0 + (i / 39.0) * 250.0,
            ts_utc=t0 + timedelta(seconds=i * 30),
        )
        for i in range(40)
    ]
    track = ParsedTrack(
        points=pts, point_count=40, segment_count=1, has_timestamps=True, has_elevation=True
    )
    df, _ = build_silver_dataframe(track, trip_id="t", stage_id="s")
    return write_silver_parquet(df, tmp_path / "climb.parquet").read_bytes()


class _SpyStore:
    def __init__(self, backing: LocalObjectStore) -> None:
        self._backing = backing
        self.read_keys: list[str] = []
        self.on_get_file: Callable[[str], None] | None = None

    def put_bytes(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        self._backing.put_bytes(key, data, content_type=content_type)

    def get_bytes(self, key: str) -> bytes:
        self.read_keys.append(key)
        return self._backing.get_bytes(key)

    def get_file(self, key: str, dest: Path) -> None:
        self.read_keys.append(key)
        if self.on_get_file is not None:
            self.on_get_file(key)
        self._backing.get_file(key, dest)

    def open_stream(
        self, key: str, *, range_header: str | None = None, chunk_size: int = 65536
    ) -> ObjectStream:
        return self._backing.open_stream(key, range_header=range_header, chunk_size=chunk_size)

    def copy(self, src_key: str, dst_key: str, *, content_type: str | None = None) -> None:
        self._backing.copy(src_key, dst_key, content_type=content_type)

    def delete(self, key: str) -> None:
        self._backing.delete(key)


def _project_with_stage(h: AppHarness) -> uuid.UUID:
    h.create_user("alice@example.com")
    client, csrf = h.login_client("alice@example.com")
    proj_id = client.post(
        "/api/v1/projects", json={"title": "Summit"}, headers={"X-CSRF-Token": csrf}
    ).json()["id"]
    resp = client.post(
        f"/api/v1/projects/{proj_id}/gpx",
        files={"file": ("s.gpx", _gpx("Stage"), "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code in (200, 201), resp.text
    return uuid.UUID(proj_id)


def _recorded_build_id(h: AppHarness, project_id: uuid.UUID, stage_id: uuid.UUID) -> str | None:
    stage = _stages(h, project_id)[0]
    bundle = parse_stage_events_parquet_bytes(
        h.store.get_bytes(stage_events_cache_key(project_id, stage_id)),
        silver_object_key=stage.silver_object_key,
        etl_version=stage.etl_version,
    )
    assert bundle is not None
    return bundle.summit_names_build_id


@pytest.fixture
def harness_with_stage(make_harness: HarnessFactory) -> tuple[AppHarness, uuid.UUID, uuid.UUID]:
    h = make_harness()
    project_id = _project_with_stage(h)
    with h.session_factory() as db:
        stages = get_project_stages(db, project_id)
    return h, project_id, stages[0].id


def test_cached_events_with_an_older_build_id_are_recomputed(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    with h.session_factory() as db:
        stages = get_project_stages(db, project_id)
    spy = _SpyStore(h.store)
    silver_key = stages[0].silver_object_key

    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-23"))
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-23"

    spy.read_keys.clear()
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-23"))
    assert silver_key not in spy.read_keys

    spy.read_keys.clear()
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-30"))
    assert silver_key in spy.read_keys
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-30"


def test_cached_events_without_a_build_id_are_recomputed_once_a_build_exists(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    with h.session_factory() as db:
        stages = get_project_stages(db, project_id)
    spy = _SpyStore(h.store)
    silver_key = stages[0].silver_object_key

    build_project_highlights(spy, project_id, stages, summit_names=SummitNames.empty())
    assert _recorded_build_id(h, project_id, stage_id) is None

    spy.read_keys.clear()
    build_project_highlights(spy, project_id, stages, summit_names=SummitNames.empty())
    assert silver_key not in spy.read_keys

    spy.read_keys.clear()
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-30"))
    assert silver_key in spy.read_keys
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-30"


def test_cached_events_are_kept_when_no_build_is_known(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    with h.session_factory() as db:
        stages = get_project_stages(db, project_id)
    spy = _SpyStore(h.store)
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-30"))

    spy.read_keys.clear()
    build_project_highlights(spy, project_id, stages, summit_names=SummitNames.empty())
    assert stages[0].silver_object_key not in spy.read_keys
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-30"


def test_highlights_endpoint_returns_summit_name_after_a_new_build(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    h, project_id, _ = harness_with_stage
    with h.session_factory() as db:
        stage = get_project_stages(db, project_id)[0]
    h.store.put_bytes(stage.silver_object_key, _climb_parquet(tmp_path))
    h.store.delete(stage_events_cache_key(project_id, stage.id))
    client, _ = h.login_client("alice@example.com")
    url = f"/api/v1/projects/{project_id}/analytics/highlights"

    monkeypatch.setattr(
        "trip_api.routers.analytics.current_summit_names", lambda _settings: SummitNames.empty()
    )
    before = client.get(url).json()["climbs"]
    assert len(before) == 1
    assert before[0]["summit_name"] is None
    assert before[0]["name"].startswith("Climb 1 (")

    monkeypatch.setattr(
        "trip_api.routers.analytics.current_summit_names", lambda _settings: _names("2026-11-30")
    )
    after = client.get(url).json()["climbs"]
    assert after[0]["summit_name"] == "Colle Esempio"
    assert after[0]["name"] == "Colle Esempio"
    assert after[0]["category"] == before[0]["category"]
    assert math.isclose(after[0]["summit_elev_m"], before[0]["summit_elev_m"])


def _stages(h: AppHarness, project_id: uuid.UUID):  # type: ignore[no-untyped-def]
    with h.session_factory() as db:
        return get_project_stages(db, project_id)


def test_cached_events_of_a_newer_build_are_kept_and_never_overwritten(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    stages = _stages(h, project_id)
    spy = _SpyStore(h.store)
    silver_key = stages[0].silver_object_key
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-30-2"))

    spy.read_keys.clear()
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-30"))
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-23"))
    assert silver_key not in spy.read_keys
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-30-2"


def test_two_processes_on_alternating_builds_recompute_at_most_once(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    stages = _stages(h, project_id)
    spy = _SpyStore(h.store)
    silver_key = stages[0].silver_object_key
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-23"))

    spy.read_keys.clear()
    for build_id in ("2026-11-30", "2026-11-23", "2026-11-30", "2026-11-23"):
        build_project_highlights(spy, project_id, stages, summit_names=_names(build_id))
    assert spy.read_keys.count(silver_key) == 1
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-30"


def test_a_newer_sidecar_written_during_a_recompute_is_not_overwritten(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    stages = _stages(h, project_id)
    spy = _SpyStore(h.store)
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-12-07"))
    newer_bytes = h.store.get_bytes(stage_events_cache_key(project_id, stage_id))
    h.store.delete(stage_events_cache_key(project_id, stage_id))

    def land_newer(key: str) -> None:
        h.store.put_bytes(stage_events_cache_key(project_id, stage_id), newer_bytes)

    spy.on_get_file = land_newer
    build_project_highlights(spy, project_id, stages, summit_names=_names("2026-11-30"))
    assert _recorded_build_id(h, project_id, stage_id) == "2026-12-07"


def test_concurrent_requests_recompute_a_stage_once(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    stages = _stages(h, project_id)
    spy = _SpyStore(h.store)
    h.store.delete(stage_events_cache_key(project_id, stage_id))
    first_read = threading.Event()
    release = threading.Event()

    def slow(key: str) -> None:
        first_read.set()
        release.wait(5.0)

    spy.on_get_file = slow
    names = _names("2026-11-30")
    threads = [
        threading.Thread(
            target=build_project_highlights,
            args=(spy, project_id, stages),
            kwargs={"summit_names": names},
        )
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    assert first_read.wait(5.0)
    release.set()
    for thread in threads:
        thread.join(30.0)
    assert spy.read_keys.count(stages[0].silver_object_key) == 1


def test_events_are_not_stored_while_no_build_is_local_yet(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    stages = _stages(h, project_id)
    h.store.delete(stage_events_cache_key(project_id, stage_id))
    out = build_project_highlights(
        h.store, project_id, stages, summit_names=SummitNames.empty(pending=True)
    )
    assert out.project_id == project_id
    with pytest.raises(FileNotFoundError):
        h.store.get_bytes(stage_events_cache_key(project_id, stage_id))


def test_events_are_stored_when_the_store_has_settled_without_a_build(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    h, project_id, stage_id = harness_with_stage
    stages = _stages(h, project_id)
    h.store.delete(stage_events_cache_key(project_id, stage_id))
    build_project_highlights(h.store, project_id, stages, summit_names=SummitNames.empty())
    assert _recorded_build_id(h, project_id, stage_id) is None


def test_persisting_events_without_a_local_build_drops_the_old_sidecar(
    harness_with_stage: tuple[AppHarness, uuid.UUID, uuid.UUID],
) -> None:
    from trip_api.services import _persist_stage_events_sidecar

    h, project_id, stage_id = harness_with_stage
    stage = _stages(h, project_id)[0]
    key = stage_events_cache_key(project_id, stage_id)
    assert h.store.exists(key)
    with materialize_silver_parquet(h.store, stage) as path:
        _persist_stage_events_sidecar(
            h.store,
            project_id,
            stage_id,
            path,
            summit_names=SummitNames.empty(pending=True),
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
        assert not h.store.exists(key)
        _persist_stage_events_sidecar(
            h.store,
            project_id,
            stage_id,
            path,
            summit_names=_names("2026-11-30"),
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
    assert _recorded_build_id(h, project_id, stage_id) == "2026-11-30"
