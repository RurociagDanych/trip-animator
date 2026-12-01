"""Summit Names: OpenStreetMap peaks, saddles and passes, and their match to a Climb."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

import numpy as np
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from pydantic import BaseModel, field_validator

from trip_telemetry.gpx_parser import EARTH_RADIUS_M, haversine_distance_m

# Thresholds of the matching rule. They come from the owner's measurement on 75 real climbs
# (true matches were 6 to 142 m from the track, false names 217 to 342 m); see
# docs/decisions/0004-summit-names-from-osm.md, section Decision, "Revised 2026-11-30".
SUMMIT_NAME_CANDIDATE_RADIUS_M = 500.0
SUMMIT_NAME_TRACK_RADIUS_M = 150.0
SUMMIT_NAME_PEAK_ELEVATION_TOLERANCE_M = 30.0
SUMMIT_NAME_TRACK_TAIL_M = 1000.0

SummitKind = Literal["peak", "saddle", "pass"]

# Passes sit on the road, so on a distance tie they beat saddles, and saddles beat peaks. The
# position in this tuple is the rank.
_KINDS: tuple[SummitKind, ...] = ("pass", "saddle", "peak")
_KIND_RANK: dict[str, int] = {kind: rank for rank, kind in enumerate(_KINDS)}
_REQUIRED_COLUMNS = ("osm_id", "name", "kind", "lat", "lon", "ele_m")
_M_PER_DEG = math.pi / 180.0 * EARTH_RADIUS_M
_BUILD_ID_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:-(\d+))?")
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
# The Europe file is expected in the tens of megabytes; this only stops a runaway download.
SUMMIT_NAMES_MAX_BYTES = 1024 * 1024 * 1024


class SummitNamesMissing(LookupError):
    """The file of a pinned build no longer exists in the trail store."""


class SummitNamesUnavailable(RuntimeError):
    """The file of a pinned build could not be loaded for now; trying again later may work.

    The message is safe to show to the user and carries no build id or URL.
    """

    MESSAGE = "Summit Names data is temporarily unavailable; try the render again"

    def __init__(self, build_id: str = "") -> None:
        super().__init__(self.MESSAGE)
        self.build_id = build_id


def build_order(build_id: str | None) -> tuple[int, int, int, int] | None:
    """Sort key of a Marked Trails build id (`YYYY-MM-DD` plus an optional same-day suffix).

    The first build of a day has no suffix and sorts as 1. None when the id has another shape.
    """
    match = _BUILD_ID_RE.fullmatch(build_id) if build_id else None
    if match is None:
        return None
    year, month, day, suffix = match.groups()
    return int(year), int(month), int(day), int(suffix) if suffix else 1


def build_is_older(build_id: str | None, than: str) -> bool:
    """True when `build_id` is missing or was published before `than`.

    Ids of another shape cannot be ordered, so any difference counts as older.
    """
    if build_id is None:
        return True
    mine, other = build_order(build_id), build_order(than)
    if mine is None or other is None:
        return build_id != than
    return mine < other


class SummitNamesPin(BaseModel):
    """Summit Names build chosen when a render was enqueued, with the checks of its file."""

    build_id: str
    sha256: str
    size_bytes: int

    @field_validator("build_id")
    @classmethod
    def _check_build_id(cls, value: str) -> str:
        if build_order(value) is None:
            raise ValueError("build_id is not a Marked Trails build id")
        return value

    @field_validator("sha256")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError("sha256 is not a SHA-256 digest")
        return value.lower()

    @field_validator("size_bytes")
    @classmethod
    def _check_size(cls, value: int) -> int:
        if not 0 < value <= SUMMIT_NAMES_MAX_BYTES:
            raise ValueError("size_bytes is out of range")
        return value


class SummitFeature(NamedTuple):
    """One named OpenStreetMap peak, saddle or pass node."""

    osm_id: int
    name: str
    kind: SummitKind
    lat: float
    lon: float
    ele_m: float | None


@dataclass(frozen=True, slots=True, eq=False)
class SummitNames:
    """Summit Name features of one Marked Trails build, queryable by position."""

    build_id: str | None
    source_path: Path | None
    pending: bool
    _osm_id: np.ndarray
    _lat: np.ndarray
    _lon: np.ndarray
    _ele: np.ndarray
    _kind: np.ndarray
    _name: pa.ChunkedArray

    @classmethod
    def empty(cls, *, pending: bool = False) -> SummitNames:
        """No features and no build: what every reader gets when nothing is published.

        `pending` marks a source that has not settled yet: a build may still arrive, so a result
        computed with these names must not be stored.
        """
        return cls._from_table(
            pa.table(
                {
                    "osm_id": pa.array([], type=pa.int64()),
                    "name": pa.array([], type=pa.string()),
                    "kind": pa.array([], type=pa.string()),
                    "lat": pa.array([], type=pa.float64()),
                    "lon": pa.array([], type=pa.float64()),
                    "ele_m": pa.array([], type=pa.float64()),
                }
            ),
            None,
            None,
            pending=pending,
        )

    @classmethod
    def from_parquet(cls, path: Path, build_id: str | None) -> SummitNames:
        """Read a `summit_names.parquet` file. Raises ValueError when its columns are wrong.

        `source_path` keeps the file so that a dbt run can read it without a second download.
        """
        table = pq.read_table(path, columns=list(_REQUIRED_COLUMNS))
        return cls._from_table(table, build_id, path)

    @classmethod
    def from_features(cls, features: Sequence[SummitFeature], build_id: str | None) -> SummitNames:
        """Build from in-memory features, for tests and callers that already hold rows."""
        table = pa.table(
            {
                "osm_id": pa.array([f.osm_id for f in features], type=pa.int64()),
                "name": pa.array([f.name for f in features], type=pa.string()),
                "kind": pa.array([f.kind for f in features], type=pa.string()),
                "lat": pa.array([f.lat for f in features], type=pa.float64()),
                "lon": pa.array([f.lon for f in features], type=pa.float64()),
                "ele_m": pa.array([f.ele_m for f in features], type=pa.float64()),
            }
        )
        return cls._from_table(table, build_id, None)

    @classmethod
    def _from_table(
        cls,
        table: pa.Table,
        build_id: str | None,
        source_path: Path | None,
        *,
        pending: bool = False,
    ) -> SummitNames:
        missing = [c for c in _REQUIRED_COLUMNS if c not in table.column_names]
        if missing:
            raise ValueError(f"summit names file lacks columns: {', '.join(missing)}")
        keep = pc.and_(
            pc.and_(pc.is_valid(table["name"]), pc.is_valid(table["lat"])),
            pc.and_(pc.is_valid(table["lon"]), pc.is_in(table["kind"], pa.array(_KINDS))),
        )
        table = table.filter(keep)
        kind_codes = np.array([_KIND_RANK[k] for k in table["kind"].to_pylist()], dtype=np.int8)
        return cls(
            build_id=build_id,
            source_path=source_path,
            pending=pending,
            _osm_id=table["osm_id"].to_numpy().astype(np.int64),
            _lat=table["lat"].to_numpy().astype(np.float64),
            _lon=table["lon"].to_numpy().astype(np.float64),
            _ele=table["ele_m"].fill_null(float("nan")).to_numpy().astype(np.float64),
            _kind=kind_codes,
            _name=table["name"],
        )

    def __len__(self) -> int:
        return int(self._osm_id.shape[0])

    def near(self, lat: float, lon: float, radius_m: float) -> list[SummitFeature]:
        """Features within `radius_m` (great-circle) of a point."""
        if len(self) == 0:
            return []
        dlat = radius_m / _M_PER_DEG * 1.01
        cos_lat = max(math.cos(math.radians(lat)), 1e-6)
        dlon = radius_m / (_M_PER_DEG * cos_lat) * 1.01
        box = (np.abs(self._lat - lat) <= dlat) & (np.abs(self._lon - lon) <= dlon)
        idx = np.flatnonzero(box)
        if idx.size == 0:
            return []
        names = self._name.take(pa.array(idx)).to_pylist()
        out: list[SummitFeature] = []
        for pos, name in zip(idx.tolist(), names, strict=True):
            f_lat = float(self._lat[pos])
            f_lon = float(self._lon[pos])
            if haversine_distance_m(lat, lon, f_lat, f_lon) > radius_m:
                continue
            ele = float(self._ele[pos])
            out.append(
                SummitFeature(
                    osm_id=int(self._osm_id[pos]),
                    name=str(name),
                    kind=_KINDS[int(self._kind[pos])],
                    lat=f_lat,
                    lon=f_lon,
                    ele_m=None if math.isnan(ele) else ele,
                )
            )
        return out


def _distance_to_track_m(
    f_lat: float,
    f_lon: float,
    *,
    origin_lat: float,
    origin_lon: float,
    x: np.ndarray,
    y: np.ndarray,
    next_x: np.ndarray,
    next_y: np.ndarray,
) -> float:
    cos_lat = math.cos(math.radians(origin_lat))
    px = (f_lon - origin_lon) * _M_PER_DEG * cos_lat
    py = (f_lat - origin_lat) * _M_PER_DEG
    dx = next_x - x
    dy = next_y - y
    len_sq = dx * dx + dy * dy
    safe = np.where(len_sq > 0.0, len_sq, 1.0)
    t = np.where(len_sq > 0.0, np.clip(((px - x) * dx + (py - y) * dy) / safe, 0.0, 1.0), 0.0)
    cx = x + t * dx
    cy = y + t * dy
    return float(np.min(np.hypot(px - cx, py - cy)))


def match_summit_name(
    names: SummitNames,
    *,
    summit_lat: float,
    summit_lon: float,
    summit_elev_m: float,
    track_lat: np.ndarray,
    track_lon: np.ndarray,
    track_segment: np.ndarray,
) -> SummitFeature | None:
    """Pick the Summit Name of a Climb, or None.

    The track arrays hold the points of the Climb and of the 1 km after it (see
    `SUMMIT_NAME_TRACK_TAIL_M`); the last point only closes the last segment. Points with a
    NaN coordinate are skipped. A feature must
    lie within `SUMMIT_NAME_CANDIDATE_RADIUS_M` of the Climb Summit and within
    `SUMMIT_NAME_TRACK_RADIUS_M` of the track; a peak with an elevation must also be within
    `SUMMIT_NAME_PEAK_ELEVATION_TOLERANCE_M` of the summit elevation. The feature closest to
    the track wins; ties go to pass, saddle, then peak.
    """
    if len(names) == 0:
        return None
    finite = np.isfinite(track_lat) & np.isfinite(track_lon)
    if not finite.all():
        track_lat, track_lon, track_segment = (
            track_lat[finite],
            track_lon[finite],
            track_segment[finite],
        )
    if track_lat.size == 0:
        return None
    candidates = names.near(summit_lat, summit_lon, SUMMIT_NAME_CANDIDATE_RADIUS_M)
    if not candidates:
        return None

    cos_lat = math.cos(math.radians(summit_lat))
    x = (track_lon - summit_lon) * _M_PER_DEG * cos_lat
    y = (track_lat - summit_lat) * _M_PER_DEG
    if x.size == 1:
        start_x, start_y, next_x, next_y = x, y, x, y
    else:
        same_segment = track_segment[:-1] == track_segment[1:]
        start_x, start_y = x[:-1], y[:-1]
        next_x = np.where(same_segment, x[1:], start_x)
        next_y = np.where(same_segment, y[1:], start_y)

    best: tuple[float, int, int] | None = None
    best_feature: SummitFeature | None = None
    for feature in candidates:
        if (
            feature.kind == "peak"
            and feature.ele_m is not None
            and abs(feature.ele_m - summit_elev_m) > SUMMIT_NAME_PEAK_ELEVATION_TOLERANCE_M
        ):
            continue
        dist = _distance_to_track_m(
            feature.lat,
            feature.lon,
            origin_lat=summit_lat,
            origin_lon=summit_lon,
            x=start_x,
            y=start_y,
            next_x=next_x,
            next_y=next_y,
        )
        if dist > SUMMIT_NAME_TRACK_RADIUS_M:
            continue
        key = (dist, _KIND_RANK[feature.kind], feature.osm_id)
        if best is None or key < best:
            best = key
            best_feature = feature
    return best_feature
