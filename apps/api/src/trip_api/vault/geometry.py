"""Vault geometry preparation from parsed tracks and telemetry frames."""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import datetime

import polars as pl
from sqlalchemy.orm import Session
from trip_telemetry import (
    ParsedTrack,
    simplify_coord_tuples_m,
)
from trip_telemetry.tiles import (
    encode_polyline,
    rasterize_track_segments,
)

from trip_api.db import (
    VaultActivity,
)
from trip_api.deps import ensure_utc
from trip_api.vault.tiles import _replace_activity_z14_tiles
from trip_api.vault.types import (
    VAULT_EXPLORER_ZOOM,
    VAULT_SYNC_STAGE_POLYLINE_MAX_POINTS,
    PreparedStageVaultGeometry,
)

logger = logging.getLogger(__name__)


def _downsample_to_summary_polyline(
    points_with_seg: Sequence[tuple[float, float, int]],
    *,
    max_points: int = VAULT_SYNC_STAGE_POLYLINE_MAX_POINTS,
) -> str | None:
    if not points_with_seg:
        return None
    simplified = list(points_with_seg)
    if len(simplified) > max_points:
        for tolerance_m in (15.0, 35.0, 75.0, 150.0, 300.0, 600.0):
            simplified = simplify_coord_tuples_m(simplified, tolerance_m)
            if len(simplified) <= max_points:
                break
    if len(simplified) > max_points:
        step = (len(simplified) - 1) / float(max_points - 1)
        indices = sorted(
            {min(len(simplified) - 1, int(round(i * step))) for i in range(max_points)}
        )
        simplified = [simplified[idx] for idx in indices]
    return str(encode_polyline([(pt[0], pt[1]) for pt in simplified]))


def _group_segments(
    points_with_seg: Sequence[tuple[float, float, int]],
) -> list[list[tuple[float, float]]]:
    segments: list[list[tuple[float, float]]] = []
    current_seg_idx: int | None = None
    current_pts: list[tuple[float, float]] = []
    for lat, lon, seg_idx in points_with_seg:
        if current_seg_idx is None or seg_idx != current_seg_idx:
            if current_pts:
                segments.append(current_pts)
            current_pts = [(lat, lon)]
            current_seg_idx = seg_idx
        else:
            current_pts.append((lat, lon))
    if current_pts:
        segments.append(current_pts)
    return segments


def _prepare_geometry_from_tuples(
    points_with_seg: Sequence[tuple[float, float, int]],
    *,
    elevations: Sequence[float] = (),
    heart_rates: Sequence[float] = (),
    watts: Sequence[float] = (),
) -> PreparedStageVaultGeometry:
    if not points_with_seg:
        return PreparedStageVaultGeometry(summary_polyline=None, tiles_z14=frozenset())

    segments = _group_segments(points_with_seg)
    tiles = frozenset(rasterize_track_segments(segments, zoom=VAULT_EXPLORER_ZOOM))
    poly = _downsample_to_summary_polyline(points_with_seg)
    lats = [p[0] for p in points_with_seg]
    lons = [p[1] for p in points_with_seg]

    return PreparedStageVaultGeometry(
        summary_polyline=poly,
        tiles_z14=tiles,
        start_lat=points_with_seg[0][0],
        start_lon=points_with_seg[0][1],
        end_lat=points_with_seg[-1][0],
        end_lon=points_with_seg[-1][1],
        min_lat=min(lats),
        max_lat=max(lats),
        min_lon=min(lons),
        max_lon=max(lons),
        elev_high_m=max(elevations) if elevations else None,
        elev_low_m=min(elevations) if elevations else None,
        avg_hr_bpm=(sum(heart_rates) / len(heart_rates)) if heart_rates else None,
        max_hr_bpm=max(heart_rates) if heart_rates else None,
        avg_watts=(sum(watts) / len(watts)) if watts else None,
    )


def prepare_vault_geometry_from_parsed_track(parsed: ParsedTrack) -> PreparedStageVaultGeometry:
    """Compute summary polyline and Z14 tiles from a `ParsedTrack` (pure CPU, no DB locks)."""
    pts: list[tuple[float, float, int]] = []
    elevs: list[float] = []
    hrs: list[float] = []
    watts: list[float] = []
    for pt in parsed.points:
        pts.append((float(pt.lat), float(pt.lon), int(pt.segment_idx)))
        if pt.elev_m is not None and math.isfinite(pt.elev_m):
            elevs.append(float(pt.elev_m))
        if pt.hr_bpm is not None and math.isfinite(pt.hr_bpm):
            hrs.append(float(pt.hr_bpm))
        if pt.watts is not None and math.isfinite(pt.watts):
            watts.append(float(pt.watts))
    return _prepare_geometry_from_tuples(pts, elevations=elevs, heart_rates=hrs, watts=watts)


def apply_strava_track_geometry(
    db: Session,
    activity: VaultActivity,
    geometry: PreparedStageVaultGeometry,
    *,
    now: datetime,
) -> None:
    """Replace canonical geometry from original provider streams without touching project stages."""
    if activity.source_provider != "strava":
        raise ValueError("Original Strava geometry requires a Strava catalog activity")
    for field in (
        "summary_polyline",
        "start_lat",
        "start_lon",
        "end_lat",
        "end_lon",
        "min_lat",
        "max_lat",
        "min_lon",
        "max_lon",
        "elev_high_m",
        "elev_low_m",
        "avg_hr_bpm",
        "max_hr_bpm",
        "avg_watts",
    ):
        setattr(activity, field, getattr(geometry, field))
    activity.has_gps = bool(geometry.tiles_z14)
    activity.tile_precision = "full_stream" if activity.has_gps else "none"
    activity.tile_count_z14 = _replace_activity_z14_tiles(
        db, vault_activity_id=activity.id, user_id=activity.user_id, tiles=geometry.tiles_z14
    )
    activity.synced_at = ensure_utc(now)


def prepare_vault_geometry_from_dataframe(df: pl.DataFrame) -> PreparedStageVaultGeometry:
    """Compute summary polyline and Z14 tiles from a Silver Polars DataFrame (pure CPU)."""
    active = df.filter(~df.get_column("is_trimmed")) if "is_trimmed" in df.columns else df
    if active.height == 0:
        return PreparedStageVaultGeometry(summary_polyline=None, tiles_z14=frozenset())

    lats = active.get_column("lat").to_list()
    lons = active.get_column("lon").to_list()
    segs = (
        active.get_column("segment_idx").to_list()
        if "segment_idx" in active.columns
        else [0] * active.height
    )
    pts = [
        (float(lat), float(lon), int(seg))
        for lat, lon, seg in zip(lats, lons, segs, strict=True)
        if lat is not None and lon is not None
    ]
    elevs = (
        [
            float(v)
            for v in active.get_column("elev_m").drop_nulls().to_list()
            if math.isfinite(float(v))
        ]
        if "elev_m" in active.columns
        else []
    )
    hrs = (
        [
            float(v)
            for v in active.get_column("hr_bpm").drop_nulls().to_list()
            if math.isfinite(float(v))
        ]
        if "hr_bpm" in active.columns
        else []
    )
    watts = (
        [
            float(v)
            for v in active.get_column("watts").drop_nulls().to_list()
            if math.isfinite(float(v))
        ]
        if "watts" in active.columns
        else []
    )
    return _prepare_geometry_from_tuples(pts, elevations=elevs, heart_rates=hrs, watts=watts)
