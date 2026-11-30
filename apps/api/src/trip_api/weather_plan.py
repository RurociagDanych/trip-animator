"""Hourly sampling of a stage: which cache cell the marker is in at each full UTC hour."""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import duckdb
from trip_object_store import ObjectStore
from trip_telemetry.stage_timeline import validate_trim

from trip_api.db import Stage
from trip_api.services import materialize_silver_parquet

CELL_DEGREES = 0.25
_CELLS_PER_DEGREE = 4
_HOUR = timedelta(hours=1)

# A stage longer than this is almost always bad timestamps, and every cell-day costs 24
# billed records.
MAX_HOURS_PER_STAGE = 24 * 14

SkipReason = Literal["no_data", "too_long", "unreadable"]


@dataclass(frozen=True, slots=True)
class TrackSample:
    """One Silver point: UTC time and raw position."""

    ts: datetime
    lat: float
    lon: float


@dataclass(frozen=True, slots=True)
class HourSample:
    """One full UTC hour of a stage and the cache cell where the marker was at that hour."""

    hour: datetime
    lat_cell: float
    lon_cell: float


@dataclass(frozen=True, slots=True)
class StagePlan:
    """The hourly samples of a stage, or the reason it cannot have weather."""

    samples: list[HourSample]
    skip_reason: SkipReason | None = None


def weather_cell(lat: float, lon: float) -> tuple[float, float]:
    """Round a point to its 0.25 degree cache cell.

    Computed as an integer cell index divided by 4 so equal cells always give
    bit-identical floats, which the cache uses as primary key parts. Exact halves round
    to the even index (Python `round`), symmetrically around zero. Longitude 180 and
    -180 are one place and both map to -180.
    """
    lon_index = round(lon * _CELLS_PER_DEGREE)
    if lon_index == 180 * _CELLS_PER_DEGREE:
        lon_index = -lon_index
    return (round(lat * _CELLS_PER_DEGREE) / _CELLS_PER_DEGREE, lon_index / _CELLS_PER_DEGREE)


def _floor_hour(ts: datetime) -> datetime:
    return ts.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def sample_hours(points: Sequence[TrackSample]) -> list[HourSample]:
    """Sample a stage at every full UTC hour from the hour at or before its first point.

    The last sample is the hour at or after the last point, except that it is dropped
    when it is the only sample of its UTC day: a whole extra cell-day would be billed for
    one interpolation endpoint. The web timeline holds the previous sample's values for
    up to an hour after it, so the end of the stage still shows weather. The position of an
    hour is the point closest in time, which clamps to the first or last point at the ends.
    Raises ValueError when the stage spans more than MAX_HOURS_PER_STAGE hours.
    """
    if not points:
        return []
    ordered = sorted(points, key=lambda p: p.ts)
    first_hour = _floor_hour(ordered[0].ts)
    last_floor = _floor_hour(ordered[-1].ts)
    last_hour = last_floor if last_floor == ordered[-1].ts.astimezone(UTC) else last_floor + _HOUR
    hour_count = int((last_hour - first_hour) / _HOUR) + 1
    if hour_count > MAX_HOURS_PER_STAGE:
        raise ValueError(f"Stage spans {hour_count} hours, above the {MAX_HOURS_PER_STAGE} cap")

    epochs = [p.ts.timestamp() for p in ordered]
    samples: list[HourSample] = []
    for offset in range(hour_count):
        hour = first_hour + offset * _HOUR
        target = hour.timestamp()
        idx = bisect_left(epochs, target)
        if idx == 0:
            nearest = ordered[0]
        elif idx == len(ordered):
            nearest = ordered[-1]
        else:
            before, after = ordered[idx - 1], ordered[idx]
            nearest = before if target - epochs[idx - 1] <= epochs[idx] - target else after
        lat_cell, lon_cell = weather_cell(nearest.lat, nearest.lon)
        samples.append(HourSample(hour=hour, lat_cell=lat_cell, lon_cell=lon_cell))
    if len(samples) > 1 and samples[-1].hour.date() != samples[-2].hour.date():
        samples.pop()
    return samples


def stage_fingerprint(stage: Stage) -> str:
    """Hash of everything that decides a stage's samples, to tell a stored plan is stale."""
    parts = [
        stage.silver_object_key,
        str(stage.etl_version),
        repr(stage.trim_start_s),
        repr(stage.trim_end_s),
        str(bool(stage.has_timestamps)),
        # Fixed slot: any change to this formula marks every stored plan stale, so shared
        # playback and new renders lose weather until each owner syncs again.
        "True",
        # A new cell size moves most samples to other cache keys, so stored plans must re-plan;
        # rows at coinciding keys are reused.
        f"cell={CELL_DEGREES!r}",
    ]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def read_track_points(
    parquet_path: Path, *, trim_start_s: float | None, trim_end_s: float | None
) -> list[TrackSample]:
    """Read the raw timed points of a Silver file, without downsampling.

    Trims are seconds after the first timestamp of the file, as in the editor. Without
    trims, points flagged as trimmed in Silver are left out.
    """
    validate_trim(trim_start_s, trim_end_s)
    con = duckdb.connect(database=":memory:")
    try:
        rel = con.read_parquet(str(parquet_path))
        cols = set(rel.columns)
        con.register("raw_telemetry", rel)
        if trim_start_s is None and trim_end_s is None:
            flag = "AND NOT COALESCE(is_trimmed, FALSE)" if "is_trimmed" in cols else ""
            rows = con.execute(
                f"""
                SELECT EPOCH_US(ts_utc)::BIGINT, lat::DOUBLE, lon::DOUBLE
                FROM raw_telemetry
                WHERE ts_utc IS NOT NULL {flag}
                ORDER BY seq ASC
                """  # noqa: S608
            ).fetchall()
        else:
            rows = con.execute(
                """
                WITH bounds AS (SELECT MIN(ts_utc) AS min_ts FROM raw_telemetry)
                SELECT EPOCH_US(p.ts_utc)::BIGINT, p.lat::DOUBLE, p.lon::DOUBLE
                FROM raw_telemetry AS p CROSS JOIN bounds
                WHERE bounds.min_ts IS NOT NULL
                  AND p.ts_utc IS NOT NULL
                  AND (CAST(? AS DOUBLE) IS NULL
                       OR (EPOCH(p.ts_utc) - EPOCH(bounds.min_ts)) >= CAST(? AS DOUBLE))
                  AND (CAST(? AS DOUBLE) IS NULL
                       OR (EPOCH(p.ts_utc) - EPOCH(bounds.min_ts)) <= CAST(? AS DOUBLE))
                ORDER BY p.seq ASC
                """,
                [trim_start_s, trim_start_s, trim_end_s, trim_end_s],
            ).fetchall()
    finally:
        con.close()
    return [
        TrackSample(ts=datetime.fromtimestamp(ts_us / 1_000_000, UTC), lat=lat, lon=lon)
        for ts_us, lat, lon in rows
        if lat is not None and lon is not None and math.isfinite(lat) and math.isfinite(lon)
    ]


def plan_stage(store: ObjectStore, stage: Stage) -> StagePlan:
    """Return the hourly samples of a stage from its raw Silver points, honouring trims.

    A stage that cannot have weather gets a skip reason: `no_data` (no timestamps, no
    usable coordinates in Silver, bad or empty trim window), `too_long` (above the hour
    cap) or `unreadable` (the Silver object cannot be read). Never raises for a bad stage.
    """
    if not stage.has_timestamps:
        return StagePlan([], "no_data")
    try:
        validate_trim(stage.trim_start_s, stage.trim_end_s)
    except ValueError:
        return StagePlan([], "no_data")
    try:
        with materialize_silver_parquet(store, stage) as parquet_path:
            points = read_track_points(
                parquet_path, trim_start_s=stage.trim_start_s, trim_end_s=stage.trim_end_s
            )
    except Exception:
        return StagePlan([], "unreadable")
    if not points:
        return StagePlan([], "no_data")
    try:
        return StagePlan(sample_hours(points))
    except ValueError:
        return StagePlan([], "too_long")
