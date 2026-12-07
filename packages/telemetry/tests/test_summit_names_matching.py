from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from summit_support import Feature, offset_latlon, write_climb_stage, write_summit_names
from trip_telemetry import (
    SummitNames,
    build_stage_events_parquet,
    extract_stage_highlights,
    match_summit_name,
    read_stage_events_parquet,
)

SUMMIT_NORTH_M = 3600.0
STAGE = "stage-climb"


@pytest.fixture
def stage_path(tmp_path: Path) -> Path:
    return write_climb_stage(tmp_path)


def _names(
    tmp_path: Path, features: list[Feature], build_id: str | None = "2026-11-30"
) -> SummitNames:
    return SummitNames.from_parquet(
        write_summit_names(tmp_path / "names.parquet", features), build_id
    )


def _highlights(stage_path: Path, names: SummitNames | None):
    return extract_stage_highlights(stage_path, stage_id=STAGE, summit_names=names)


def _summit_elev(stage_path: Path) -> float:
    bundle = _highlights(stage_path, None)
    assert len(bundle.climbs) == 1
    return bundle.climbs[0].summit_elev_m


def test_no_summit_names_keeps_generated_name_and_no_summit_name(stage_path: Path) -> None:
    climb = _highlights(stage_path, None).climbs[0]
    assert climb.summit_name is None
    assert climb.name.startswith("Climb 1 (")


def test_empty_summit_names_give_no_summit_name(stage_path: Path) -> None:
    climb = _highlights(stage_path, SummitNames.empty()).climbs[0]
    assert climb.summit_name is None
    assert climb.name.startswith("Climb 1 (")


def test_pass_on_the_track_gives_summit_name_and_name(stage_path: Path, tmp_path: Path) -> None:
    names = _names(tmp_path, [Feature(1, "Colle Esempio", "pass", SUMMIT_NORTH_M, 0.0, None)])
    climb = _highlights(stage_path, names).climbs[0]
    assert climb.summit_name == "Colle Esempio"
    assert climb.name == "Colle Esempio"


def test_feature_140_m_from_track_matches_and_160_m_does_not(
    stage_path: Path, tmp_path: Path
) -> None:
    near = _names(tmp_path, [Feature(1, "Near", "pass", SUMMIT_NORTH_M, 140.0, None)])
    far = _names(tmp_path, [Feature(1, "Far", "pass", SUMMIT_NORTH_M, 160.0, None)])
    assert _highlights(stage_path, near).climbs[0].summit_name == "Near"
    assert _highlights(stage_path, far).climbs[0].summit_name is None


def test_feature_beyond_500_m_of_the_summit_is_not_a_candidate(
    stage_path: Path, tmp_path: Path
) -> None:
    on_track_600_m_before = _names(
        tmp_path, [Feature(1, "Too far", "pass", SUMMIT_NORTH_M - 600.0, 0.0, None)]
    )
    on_track_400_m_before = _names(
        tmp_path, [Feature(1, "In range", "pass", SUMMIT_NORTH_M - 400.0, 0.0, None)]
    )
    assert _highlights(stage_path, on_track_600_m_before).climbs[0].summit_name is None
    assert _highlights(stage_path, on_track_400_m_before).climbs[0].summit_name == "In range"


def test_peak_40_m_higher_than_the_summit_does_not_match(stage_path: Path, tmp_path: Path) -> None:
    elev = _summit_elev(stage_path)
    higher = _names(tmp_path, [Feature(1, "Higher", "peak", SUMMIT_NORTH_M, 20.0, elev + 40.0)])
    same = _names(tmp_path, [Feature(1, "Same", "peak", SUMMIT_NORTH_M, 20.0, elev + 25.0)])
    assert _highlights(stage_path, higher).climbs[0].summit_name is None
    assert _highlights(stage_path, same).climbs[0].summit_name == "Same"


def test_peak_without_elevation_matches(stage_path: Path, tmp_path: Path) -> None:
    names = _names(tmp_path, [Feature(1, "No ele", "peak", SUMMIT_NORTH_M, 20.0, None)])
    assert _highlights(stage_path, names).climbs[0].summit_name == "No ele"


@pytest.mark.parametrize("kind", ["pass", "saddle"])
def test_pass_or_saddle_with_large_elevation_difference_still_matches(
    stage_path: Path, tmp_path: Path, kind: str
) -> None:
    elev = _summit_elev(stage_path)
    names = _names(tmp_path, [Feature(1, "Road feature", kind, SUMMIT_NORTH_M, 5.0, elev - 200.0)])
    assert _highlights(stage_path, names).climbs[0].summit_name == "Road feature"


def test_feature_closest_to_the_track_wins(stage_path: Path, tmp_path: Path) -> None:
    names = _names(
        tmp_path,
        [
            Feature(1, "Farther", "pass", SUMMIT_NORTH_M, 100.0, None),
            Feature(2, "Closer", "peak", SUMMIT_NORTH_M - 100.0, 30.0, None),
        ],
    )
    assert _highlights(stage_path, names).climbs[0].summit_name == "Closer"


def test_ties_go_to_pass_then_saddle_then_peak(stage_path: Path, tmp_path: Path) -> None:
    def tied(kinds: list[str]) -> SummitNames:
        return _names(
            tmp_path,
            [
                Feature(i + 1, kind.title(), kind, SUMMIT_NORTH_M, 50.0, None)
                for i, kind in enumerate(kinds)
            ],
        )

    assert _highlights(stage_path, tied(["peak", "saddle", "pass"])).climbs[0].summit_name == "Pass"
    assert _highlights(stage_path, tied(["peak", "saddle"])).climbs[0].summit_name == "Saddle"
    assert _highlights(stage_path, tied(["peak"])).climbs[0].summit_name == "Peak"


def test_track_after_a_loop_beyond_one_km_past_the_climb_is_ignored(tmp_path: Path) -> None:
    stage = write_climb_stage(
        tmp_path,
        legs=[
            (SUMMIT_NORTH_M + 1100.0, 0.0, 20, 1180.0),
            (SUMMIT_NORTH_M + 1100.0, 450.0, 8, 1150.0),
            (SUMMIT_NORTH_M - 200.0, 450.0, 30, 1050.0),
        ],
    )
    loop_only = _names(tmp_path, [Feature(1, "Loop", "pass", SUMMIT_NORTH_M, 450.0, None)])
    assert _highlights(stage, loop_only).climbs[0].summit_name is None


def test_events_record_the_summit_names_build_id(stage_path: Path, tmp_path: Path) -> None:
    names = _names(
        tmp_path, [Feature(1, "Colle Esempio", "pass", SUMMIT_NORTH_M, 0.0, None)], "2026-11-30"
    )
    events_path = tmp_path / "events.parquet"
    build_stage_events_parquet(
        stage_path,
        events_path,
        stage_id=STAGE,
        summit_names=names,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    loaded = read_stage_events_parquet(
        events_path,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert loaded is not None
    assert loaded.summit_names_build_id == "2026-11-30"
    assert loaded.climbs[0].summit_name == "Colle Esempio"


def test_geo_context_passes_are_summit_names_of_pass_and_saddle_climbs(
    stage_path: Path, tmp_path: Path
) -> None:
    as_pass = _highlights(
        stage_path, _names(tmp_path, [Feature(1, "Colle A", "pass", SUMMIT_NORTH_M, 0.0, None)])
    )
    as_saddle = _highlights(
        stage_path, _names(tmp_path, [Feature(1, "Sella B", "saddle", SUMMIT_NORTH_M, 0.0, None)])
    )
    as_peak = _highlights(
        stage_path, _names(tmp_path, [Feature(1, "Monte C", "peak", SUMMIT_NORTH_M, 0.0, None)])
    )
    assert as_pass.geo_context.passes == ["Colle A"]
    assert as_saddle.geo_context.passes == ["Sella B"]
    assert as_peak.geo_context.passes == []
    assert as_peak.climbs[0].summit_name == "Monte C"


def test_tail_is_clipped_at_one_km_inside_a_long_segment(tmp_path: Path) -> None:
    stage = write_climb_stage(
        tmp_path,
        legs=[
            (SUMMIT_NORTH_M + 800.0, 0.0, 10, 1200.0),
            (SUMMIT_NORTH_M - 600.0, 300.0, 1, 1100.0),
        ],
    )
    on_far_part = _names(tmp_path, [Feature(1, "Far part", "pass", SUMMIT_NORTH_M, 171.4, None)])
    on_clipped_part = _names(
        tmp_path, [Feature(1, "Near part", "pass", SUMMIT_NORTH_M + 300.0, 30.0, None)]
    )
    assert _highlights(stage, on_far_part).climbs[0].summit_name is None
    assert _highlights(stage, on_clipped_part).climbs[0].summit_name == "Near part"


def _match(names: SummitNames, lats: list[float], lons: list[float]) -> str | None:
    lat, lon = offset_latlon(SUMMIT_NORTH_M, 0.0)
    found = match_summit_name(
        names,
        summit_lat=lat,
        summit_lon=lon,
        summit_elev_m=1250.0,
        track_lat=np.array(lats),
        track_lon=np.array(lons),
        track_segment=np.zeros(len(lats), dtype=np.int64),
    )
    return found.name if found is not None else None


def test_nan_track_points_are_skipped(tmp_path: Path) -> None:
    names = _names(tmp_path, [Feature(1, "On track", "pass", SUMMIT_NORTH_M - 100.0, 0.0, None)])
    south = offset_latlon(SUMMIT_NORTH_M - 300.0, 0.0)
    north = offset_latlon(SUMMIT_NORTH_M + 100.0, 0.0)
    nan = float("nan")
    assert _match(names, [south[0], nan, north[0]], [south[1], nan, north[1]]) == "On track"
    assert _match(names, [nan, nan], [nan, nan]) is None
