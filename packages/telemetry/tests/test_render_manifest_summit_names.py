from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from summit_support import offset_latlon, write_climb_stage
from trip_telemetry import (
    MARKED_TRAILS_PIN_KEY,
    StageRecord,
    SummitFeature,
    SummitNames,
    build_render_bundle,
)

SUMMIT_NORTH_M = 3600.0


class _Store:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self._blobs = blobs

    def get_bytes(self, key: str) -> bytes:
        return self._blobs[key]


class _Source:
    def __init__(self, current: SummitNames, pinned: dict[str, SummitNames]) -> None:
        self._current = current
        self._pinned = pinned
        self.calls: list[str] = []

    def current(self) -> SummitNames:
        self.calls.append("current")
        return self._current

    def pinned(self, build_id: str) -> SummitNames:
        self.calls.append(f"pinned:{build_id}")
        return self._pinned.get(build_id, SummitNames.empty())


def _names(name: str, build_id: str) -> SummitNames:
    lat, lon = offset_latlon(SUMMIT_NORTH_M, 0.0)
    return SummitNames.from_features([SummitFeature(1, name, "pass", lat, lon, None)], build_id)


@pytest.fixture
def stage_and_store(tmp_path: Path) -> tuple[StageRecord, _Store]:
    stage_id = uuid.uuid4()
    parquet = write_climb_stage(tmp_path, stage_id=str(stage_id))
    key = f"silver/p/{stage_id}.parquet"
    stage = StageRecord(
        id=stage_id,
        project_id=uuid.uuid4(),
        name="Day 1",
        stage_order=0,
        day_index=1,
        trim_start_s=None,
        trim_end_s=None,
        silver_object_key=key,
        distance_m=3600.0,
        elevation_gain_m=250.0,
        moving_seconds=1170.0,
        elapsed_seconds=1170.0,
        has_timestamps=True,
    )
    return stage, _Store({key: parquet.read_bytes()})


def _climbs(
    stage: StageRecord, store: _Store, source: _Source | None, spec_extra: dict[str, object]
):
    return build_render_bundle(
        job_id=uuid.uuid4(),
        project_id=stage.project_id,
        project_title="Climb",
        spec_json={"resolution": "1280x720", "duration_seconds": 5.0, **spec_extra},
        stages=[stage],
        store=store,
        summit_names=source,
    ).manifest.climbs


def test_manifest_climb_carries_summit_name_and_name(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    source = _Source(_names("Colle Esempio", "2026-11-30"), {})
    climb = _climbs(stage, store, source, {})[0]
    assert climb.summit_name == "Colle Esempio"
    assert climb.name == "Colle Esempio"
    assert source.calls == ["current"]


def test_manifest_without_summit_names_has_no_summit_name_and_generated_name(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    climb = _climbs(stage, store, None, {})[0]
    assert climb.summit_name is None
    assert climb.name.startswith("Climb 1 (")


def test_manifest_uses_the_summit_names_of_the_pinned_build(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    source = _Source(
        _names("Newer name", "2026-11-30"), {"2026-11-23": _names("Pinned name", "2026-11-23")}
    )
    pin = {
        "build_id": "2026-11-23",
        "pmtiles_key": "builds/2026-11-23/marked-trails.pmtiles",
        "osm_data_date": None,
        "base_url": "https://trails.example.test",
    }
    climb = _climbs(stage, store, source, {MARKED_TRAILS_PIN_KEY: pin})[0]
    assert climb.summit_name == "Pinned name"
    assert source.calls == ["pinned:2026-11-23"]


def test_manifest_skips_summit_names_when_climb_callouts_are_off(
    stage_and_store: tuple[StageRecord, _Store],
) -> None:
    stage, store = stage_and_store
    source = _Source(_names("Colle Esempio", "2026-11-30"), {})
    assert _climbs(stage, store, source, {"show_climb_callouts": False}) == []
    assert source.calls == []
