from __future__ import annotations

import hashlib
import importlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from trip_object_store import LocalObjectStore
from trip_telemetry import (
    SUMMIT_NAMES_PIN_KEY,
    SummitNamesLoader,
    SummitNamesUnavailable,
    TrackPoint,
    build_silver_dataframe,
    write_silver_parquet,
)
from trip_telemetry.schemas import ParsedTrack
from trip_worker import StageRecord, runner
from trip_worker.config import WorkerSettings

BASE = "https://trails.example.test/marked-trails"
BASE_LAT = 46.0
BASE_LON = 10.0
M_PER_DEG_LAT = 111_194.9


def _names_file(path: Path, name: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "osm_id": pa.array([1], type=pa.int64()),
                "name": [name],
                "kind": ["pass"],
                "lat": [BASE_LAT + 3600.0 / M_PER_DEG_LAT],
                "lon": [BASE_LON],
                "ele_m": pa.array([None], type=pa.float64()),
            }
        ),
        path,
    )
    return path.read_bytes()


class _TrailStore:
    def __init__(self, tmp_path: Path) -> None:
        self.files = {
            "builds/2026-11-23/summit_names.parquet": _names_file(
                tmp_path / "old.parquet", "Pinned name"
            ),
            "builds/2026-11-30/summit_names.parquet": _names_file(
                tmp_path / "new.parquet", "Current name"
            ),
        }
        current = self.files["builds/2026-11-30/summit_names.parquet"]
        self.pointer = {
            "schema_version": 1,
            "current_build_id": "2026-11-30",
            "pmtiles_key": "builds/2026-11-30/marked-trails.pmtiles",
            "summit_names_key": "builds/2026-11-30/summit_names.parquet",
            "summit_names_size_bytes": len(current),
            "summit_names_sha256": hashlib.sha256(current).hexdigest(),
        }
        self.requests: list[str] = []
        self.pinned_file_status: int | None = None

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            key = str(request.url).removeprefix(BASE + "/")
            if key == "current.json":
                return httpx.Response(200, content=json.dumps(self.pointer).encode())
            if self.pinned_file_status is not None and key.startswith("builds/2026-11-23/"):
                return httpx.Response(self.pinned_file_status)
            if key in self.files:
                return httpx.Response(200, content=self.files[key])
            return httpx.Response(404)

        return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    module = importlib.import_module("trip_telemetry.summit_names_loader")
    monkeypatch.setattr(module, "_pause", lambda seconds: None)


@pytest.fixture
def prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[LocalObjectStore, StageRecord, _TrailStore]:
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
    project_id, stage_id = uuid.uuid4(), uuid.uuid4()
    df, summary = build_silver_dataframe(track, trip_id=str(project_id), stage_id=str(stage_id))
    parquet = write_silver_parquet(df, tmp_path / "stage.parquet")
    store = LocalObjectStore(tmp_path / "objects")
    key = f"silver/{project_id}/{stage_id}.parquet"
    store.put_bytes(key, parquet.read_bytes())
    stage = StageRecord(
        id=stage_id,
        project_id=project_id,
        name="Climb",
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
    trails = _TrailStore(tmp_path)
    loader = SummitNamesLoader(BASE, cache_dir=tmp_path / "cache", transport=trails.transport())
    monkeypatch.setattr(runner, "is_job_cancelled", lambda *_a, **_k: False)
    monkeypatch.setattr(runner, "load_project_title", lambda *_a, **_k: "Climb")
    monkeypatch.setattr(runner, "load_project_stages", lambda *_a, **_k: [stage])
    monkeypatch.setattr(runner, "load_project_photos", lambda *_a, **_k: [])
    monkeypatch.setattr(runner, "summit_names_loader", lambda *_a, **_k: loader)
    return store, stage, trails


def _summit_name(
    store: LocalObjectStore, stage: StageRecord, spec_extra: dict[str, Any]
) -> str | None:
    cancelled, manifest, _ = runner._load_manifest_and_photo_assets(
        None,  # type: ignore[arg-type]
        job_id=uuid.uuid4(),
        project_id=stage.project_id,
        spec_json={"resolution": "1280x720", "duration_seconds": 5.0, **spec_extra},
        settings=WorkerSettings(marked_trails_base_url=BASE),
        store=store,
        load_assets=False,
    )
    assert not cancelled
    assert manifest is not None
    assert len(manifest.climbs) == 1
    return manifest.climbs[0].summit_name


def _pin(trails: _TrailStore, build_id: str) -> dict[str, object]:
    data = trails.files[f"builds/{build_id}/summit_names.parquet"]
    return {
        "build_id": build_id,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
    }


def test_worker_manifest_uses_the_summit_names_of_the_pinned_build(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
) -> None:
    store, stage, trails = prepared
    pin = _pin(trails, "2026-11-23")
    assert _summit_name(store, stage, {SUMMIT_NAMES_PIN_KEY: pin}) == "Pinned name"
    assert not any(url.endswith("current.json") for url in trails.requests)


def test_worker_manifest_fails_retryably_when_the_pinned_file_fails_its_checksum(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
) -> None:
    store, stage, trails = prepared
    pin = {**_pin(trails, "2026-11-23"), "sha256": "0" * 64}
    with pytest.raises(SummitNamesUnavailable) as caught:
        _summit_name(store, stage, {SUMMIT_NAMES_PIN_KEY: pin})
    assert not isinstance(caught.value, ValueError)


def test_worker_manifest_fails_retryably_on_a_server_error_for_the_pinned_file(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
) -> None:
    store, stage, trails = prepared
    pin = _pin(trails, "2026-11-23")
    trails.pinned_file_status = 500
    with pytest.raises(SummitNamesUnavailable):
        _summit_name(store, stage, {SUMMIT_NAMES_PIN_KEY: pin})
    assert not any(url.endswith("2026-11-30/summit_names.parquet") for url in trails.requests)


def test_worker_manifest_falls_back_to_the_current_build_when_the_pinned_file_is_gone(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
) -> None:
    store, stage, trails = prepared
    pin = _pin(trails, "2026-11-23")
    del trails.files["builds/2026-11-23/summit_names.parquet"]
    assert _summit_name(store, stage, {SUMMIT_NAMES_PIN_KEY: pin}) == "Current name"


def test_worker_manifest_without_a_pin_has_no_summit_name(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
) -> None:
    store, stage, trails = prepared
    assert _summit_name(store, stage, {}) is None
    assert trails.requests == []


def test_worker_passes_its_settings_to_the_loader(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, stage, trails = prepared
    seen: list[tuple[tuple[object, ...], dict[str, object]]] = []
    inner = SummitNamesLoader("", cache_dir=Path("/nonexistent"), transport=trails.transport())

    def spy(*args: object, **kwargs: object) -> SummitNamesLoader:
        seen.append((args, kwargs))
        return inner

    monkeypatch.setattr(runner, "summit_names_loader", spy)
    runner._load_manifest_and_photo_assets(
        None,  # type: ignore[arg-type]
        job_id=uuid.uuid4(),
        project_id=stage.project_id,
        spec_json={"resolution": "1280x720", "duration_seconds": 5.0},
        settings=WorkerSettings(
            marked_trails_base_url="/tiles/marked-trails", render_base_url="http://web.test"
        ),
        store=store,
        load_assets=False,
    )
    assert seen == [
        (("/tiles/marked-trails",), {"render_origin": "http://web.test", "service": "worker"})
    ]


def test_worker_manifest_without_a_base_url_has_no_summit_name(
    prepared: tuple[LocalObjectStore, StageRecord, _TrailStore],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store, stage, trails = prepared
    empty = SummitNamesLoader("", cache_dir=tmp_path / "none", transport=trails.transport())
    monkeypatch.setattr(runner, "summit_names_loader", lambda *_a, **_k: empty)
    assert _summit_name(store, stage, {}) is None
    assert trails.requests == []


def test_a_summit_names_outage_gets_a_clear_job_error() -> None:
    message = runner._sanitize_error_message(SummitNamesUnavailable("2026-11-23"))
    assert message == "Summit Names data is temporarily unavailable; try the render again"
