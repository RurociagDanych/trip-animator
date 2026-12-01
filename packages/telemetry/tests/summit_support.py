from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from trip_telemetry import TrackPoint, build_silver_dataframe, write_silver_parquet
from trip_telemetry.schemas import ParsedTrack

BASE_LAT = 46.0
BASE_LON = 10.0
M_PER_DEG_LAT = 111_194.9
M_PER_DEG_LON = M_PER_DEG_LAT * math.cos(math.radians(BASE_LAT))


class Feature(NamedTuple):
    osm_id: int
    name: str
    kind: str
    north_m: float
    east_m: float
    ele_m: float | None
    stage: int = 0


def offset_latlon(north_m: float, east_m: float, stage: int = 0) -> tuple[float, float]:
    """Point north_m metres north and east_m metres east of the climb start of a stage.

    Stages sit 0.1 degrees of longitude apart so that several stages share one names file.
    """
    return BASE_LAT + north_m / M_PER_DEG_LAT, BASE_LON + stage * 0.1 + east_m / M_PER_DEG_LON


def write_summit_names(path: Path, features: Sequence[Feature]) -> Path:
    lats, lons = [], []
    for f in features:
        lat, lon = offset_latlon(f.north_m, f.east_m, f.stage)
        lats.append(lat)
        lons.append(lon)
    table = pa.table(
        {
            "osm_id": pa.array([f.osm_id for f in features], type=pa.int64()),
            "name": pa.array([f.name for f in features], type=pa.string()),
            "kind": pa.array([f.kind for f in features], type=pa.string()),
            "lat": pa.array(lats, type=pa.float64()),
            "lon": pa.array(lons, type=pa.float64()),
            "ele_m": pa.array([f.ele_m for f in features], type=pa.float64()),
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)
    return path


def write_climb_stage(
    tmp_path: Path,
    *,
    name: str = "climb",
    stage_id: str = "stage-climb",
    stage_index: int = 0,
    legs: Sequence[tuple[float, float, int, float]] | None = None,
) -> Path:
    """Silver Parquet of a straight northward climb of 3.6 km from 1000 m to 1250 m.

    `legs` is an optional list of (north_m, east_m, points, end_elev_m) legs appended after
    the summit as straight lines from the previous point.
    """
    t0 = datetime(2001, 7, 15, 12, 0, 0, tzinfo=UTC)
    pts: list[TrackPoint] = []
    n_climb = 40
    for i in range(n_climb):
        frac = i / (n_climb - 1)
        lat, lon = offset_latlon(frac * 3600.0, 0.0, stage_index)
        pts.append(
            TrackPoint(
                lat=lat,
                lon=lon,
                elev_m=1000.0 + frac * 250.0,
                ts_utc=t0 + timedelta(seconds=i * 30),
                hr_bpm=150,
                watts=280,
            )
        )
    cur_n, cur_e, cur_elev = 3600.0, 0.0, 1250.0
    step = n_climb
    for leg_n, leg_e, count, end_elev in legs or ():
        for k in range(1, count + 1):
            frac = k / count
            lat, lon = offset_latlon(
                cur_n + (leg_n - cur_n) * frac, cur_e + (leg_e - cur_e) * frac, stage_index
            )
            pts.append(
                TrackPoint(
                    lat=lat,
                    lon=lon,
                    elev_m=cur_elev + (end_elev - cur_elev) * frac,
                    ts_utc=t0 + timedelta(seconds=step * 30),
                    hr_bpm=120,
                    watts=0,
                )
            )
            step += 1
        cur_n, cur_e, cur_elev = leg_n, leg_e, end_elev
    track = ParsedTrack(
        name=name,
        points=pts,
        point_count=len(pts),
        segment_count=1,
        has_timestamps=True,
        has_elevation=True,
    )
    df, _ = build_silver_dataframe(track, trip_id="trip-summit", stage_id=stage_id)
    return write_silver_parquet(df, tmp_path / f"{stage_id}.parquet")


def write_gap_stage(tmp_path: Path, *, stage_id: str = "stage-gap", stage_index: int = 0) -> Path:
    """Silver Parquet of a climb followed by a GPS gap that jumps 400 m east, then a descent."""
    t0 = datetime(2001, 7, 15, 12, 0, 0, tzinfo=UTC)
    pts: list[TrackPoint] = []
    for i in range(40):
        frac = i / 39
        lat, lon = offset_latlon(frac * 3600.0, 0.0, stage_index)
        pts.append(
            TrackPoint(
                lat=lat,
                lon=lon,
                elev_m=1000.0 + frac * 250.0,
                ts_utc=t0 + timedelta(seconds=30 * i),
                segment_idx=0,
            )
        )
    for k in range(1, 20):
        lat, lon = offset_latlon(3600.0 - k * 40.0, 400.0 + k * 5.0, stage_index)
        pts.append(
            TrackPoint(
                lat=lat,
                lon=lon,
                elev_m=1250.0 - k * 3.0,
                ts_utc=t0 + timedelta(seconds=30 * (40 + k)),
                segment_idx=1,
            )
        )
    track = ParsedTrack(
        points=pts,
        point_count=len(pts),
        segment_count=2,
        has_timestamps=True,
        has_elevation=True,
    )
    df, _ = build_silver_dataframe(track, trip_id="trip-summit", stage_id=stage_id)
    return write_silver_parquet(df, tmp_path / f"{stage_id}.parquet")
