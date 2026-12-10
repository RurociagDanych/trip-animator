"""Upserting Strava gear and activity payloads into the Vault."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from trip_telemetry import (
    infer_activity_type_from_strava,
)
from trip_telemetry.tiles import (
    decode_polyline,
    rasterize_polyline_tiles,
)

from trip_api.db import (
    Project,
    Stage,
    VaultActivity,
    VaultActivityTile,
    VaultGear,
)
from trip_api.deps import ensure_utc
from trip_api.vault.parsing import (
    _opt_float,
    _opt_str,
    _parse_latlng_pair,
    parse_strava_timestamps,
)
from trip_api.vault.state import bump_user_vault_version
from trip_api.vault.tiles import _replace_activity_z14_tiles, recompute_user_chronological_new_tiles
from trip_api.vault.types import (
    _INDOOR_VIRTUAL_SPORT_TYPES,
    VAULT_EXPLORER_ZOOM,
    UpsertActivityResult,
)

logger = logging.getLogger(__name__)


def upsert_strava_gears(
    db: Session,
    *,
    user_id: uuid.UUID,
    athlete_payload: Mapping[str, Any],
    now: datetime,
) -> dict[str, str]:
    """Upsert bikes and shoes from Strava `/api/v3/athlete` into `vault_gears`."""
    existing_rows = list(
        db.scalars(
            select(VaultGear).where(
                VaultGear.user_id == user_id,
                VaultGear.provider == "strava",
            )
        ).all()
    )
    by_id = {row.gear_id: row for row in existing_rows}
    names_by_id: dict[str, str] = {row.gear_id: row.name for row in existing_rows}

    for key_name, gear_type in (("bikes", "bike"), ("shoes", "shoe")):
        raw_items = athlete_payload.get(key_name)
        if not isinstance(raw_items, list):
            continue
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            gear_id = _opt_str(entry.get("id"), 64)
            gear_name = _opt_str(entry.get("name"), 160)
            if not gear_id or not gear_name:
                continue
            distance_m = _opt_float(entry.get("distance")) or 0.0
            is_primary = bool(entry.get("primary"))
            existing = by_id.get(gear_id)
            if existing is None:
                row = VaultGear(
                    user_id=user_id,
                    provider="strava",
                    gear_id=gear_id,
                    name=gear_name,
                    gear_type=gear_type,
                    distance_m=distance_m,
                    is_primary=is_primary,
                    updated_at=ensure_utc(now),
                )
                db.add(row)
                by_id[gear_id] = row
            else:
                existing.name = gear_name
                existing.gear_type = gear_type
                existing.distance_m = distance_m
                existing.is_primary = is_primary
                existing.updated_at = ensure_utc(now)
            names_by_id[gear_id] = gear_name
    db.flush()
    return names_by_id


def upsert_strava_activity_to_vault(
    db: Session,
    *,
    user_id: uuid.UUID,
    item: Mapping[str, Any],
    now: datetime,
    gear_names_by_id: Mapping[str, str] | None = None,
    existing_by_ext_id: Mapping[str, VaultActivity] | None = None,
) -> UpsertActivityResult:
    """Upsert a single Strava Summary/Detail activity into `vault_activities` and Z14 tiles."""
    raw_id = item.get("id")
    if not isinstance(raw_id, int) or isinstance(raw_id, bool) or raw_id <= 0:
        raise ValueError("Strava activity missing valid integer id")

    strava_id = int(raw_id)
    ext_id = str(strava_id)
    now_utc = ensure_utc(now)

    name = _opt_str(item.get("name"), 200) or f"Strava {strava_id}"
    raw_sport = _opt_str(item.get("sport_type") or item.get("type"), 64) or ""
    activity_type = infer_activity_type_from_strava(raw_sport or None, name)
    started_at, started_at_local, local_date, timezone_name, utc_offset_s = parse_strava_timestamps(
        item, fallback_now=now_utc
    )

    is_indoor_virtual = (
        bool(item.get("trainer")) or raw_sport.lower() in _INDOOR_VIRTUAL_SPORT_TYPES
    )
    is_commute = bool(item.get("commute"))
    is_private = bool(item.get("private"))

    raw_map = item.get("map")
    map_obj: Mapping[str, Any] = raw_map if isinstance(raw_map, Mapping) else {}
    summary_polyline = _opt_str(map_obj.get("summary_polyline") or map_obj.get("polyline"))
    start_pair = _parse_latlng_pair(item.get("start_latlng"))
    end_pair = _parse_latlng_pair(item.get("end_latlng"))

    decoded_points: list[tuple[float, float]] = []
    if summary_polyline and not is_indoor_virtual:
        try:
            decoded_points = decode_polyline(summary_polyline)
        except Exception:
            decoded_points = []

    has_gps = bool(
        start_pair is not None and summary_polyline and decoded_points and not is_indoor_virtual
    )

    min_lat: float | None = None
    max_lat: float | None = None
    min_lon: float | None = None
    max_lon: float | None = None
    start_lat: float | None = start_pair[0] if start_pair else None
    start_lon: float | None = start_pair[1] if start_pair else None
    end_lat: float | None = end_pair[0] if end_pair else None
    end_lon: float | None = end_pair[1] if end_pair else None

    if has_gps and decoded_points:
        lats = [pt[0] for pt in decoded_points]
        lons = [pt[1] for pt in decoded_points]
        min_lat = min(lats)
        max_lat = max(lats)
        min_lon = min(lons)
        max_lon = max(lons)
        if start_lat is None:
            start_lat, start_lon = decoded_points[0]
        if end_lat is None:
            end_lat, end_lon = decoded_points[-1]
    elif not has_gps:
        summary_polyline = None
        start_lat = None
        start_lon = None
        end_lat = None
        end_lon = None

    gear_id = _opt_str(item.get("gear_id"), 64)
    raw_gear = item.get("gear")
    gear_obj: Mapping[str, Any] = raw_gear if isinstance(raw_gear, Mapping) else {}
    gear_name = _opt_str(gear_obj.get("name"), 120)
    if gear_name is None and gear_id and gear_names_by_id is not None:
        gear_name = _opt_str(gear_names_by_id.get(gear_id), 120)
    if gear_name is None and gear_id:
        gear_row = db.get(VaultGear, (user_id, "strava", gear_id))
        if gear_row is not None:
            gear_name = gear_row.name[:120]

    existing: VaultActivity | None
    if existing_by_ext_id is not None:
        existing = existing_by_ext_id.get(ext_id)
        if existing is not None:
            db.refresh(existing, with_for_update=True)
    else:
        existing = db.scalar(
            select(VaultActivity)
            .where(
                VaultActivity.user_id == user_id,
                VaultActivity.source_provider == "strava",
                VaultActivity.external_activity_id == ext_id,
            )
            .with_for_update()
        )

    if existing is not None and existing.disconnected_at is not None:
        return UpsertActivityResult(existing, False, existing.has_gps, False)

    raw_meta: dict[str, object] = {}
    # Preserve measurement presence separately from legacy non-null columns.
    # Missing provider fields are unknown; an explicitly reported zero is known.
    for metric_key in ("distance", "total_elevation_gain", "moving_time", "elapsed_time"):
        metric_value = _opt_float(item.get(metric_key))
        if metric_value is not None:
            raw_meta[metric_key] = metric_value
    for meta_key in (
        "device_name",
        "achievement_count",
        "kudos_count",
        "pr_count",
        "trainer",
        "manual",
        "workout_type",
        "location_country",
        "location_city",
    ):
        if meta_key in item and item[meta_key] is not None:
            raw_meta[meta_key] = item[meta_key]

    primary_country = _opt_str(item.get("location_country"), 64)
    created = existing is None
    if existing is None:
        act = VaultActivity(
            user_id=user_id,
            source_provider="strava",
            external_activity_id=ext_id,
            strava_activity_id=strava_id,
            name=name,
            raw_sport_type=raw_sport,
            activity_type=activity_type,
            started_at=started_at,
            started_at_local=started_at_local,
            local_date=local_date,
            timezone_name=timezone_name,
            utc_offset_s=utc_offset_s,
            distance_m=_opt_float(item.get("distance")) or 0.0,
            elevation_gain_m=_opt_float(item.get("total_elevation_gain")) or 0.0,
            elev_high_m=_opt_float(item.get("elev_high")),
            elev_low_m=_opt_float(item.get("elev_low")),
            moving_seconds=_opt_float(item.get("moving_time")) or 0.0,
            elapsed_seconds=_opt_float(item.get("elapsed_time")) or 0.0,
            avg_speed_mps=_opt_float(item.get("average_speed")),
            max_speed_mps=_opt_float(item.get("max_speed")),
            avg_hr_bpm=_opt_float(item.get("average_heartrate")),
            max_hr_bpm=_opt_float(item.get("max_heartrate")),
            avg_watts=_opt_float(item.get("average_watts")),
            weighted_watts=_opt_float(item.get("weighted_average_watts")),
            kilojoules=_opt_float(item.get("kilojoules")),
            avg_cadence=_opt_float(item.get("average_cadence")),
            suffer_score=_opt_float(item.get("suffer_score")),
            gear_id=gear_id,
            gear_name=gear_name,
            is_commute=is_commute,
            is_indoor_virtual=is_indoor_virtual,
            is_private=is_private,
            has_gps=has_gps,
            start_lat=start_lat,
            start_lon=start_lon,
            end_lat=end_lat,
            end_lon=end_lon,
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=min_lon,
            max_lon=max_lon,
            summary_polyline=summary_polyline,
            tile_precision="none",
            tile_count_z14=0,
            new_tiles_z14_count=0,
            primary_country=primary_country,
            raw_metadata_json=raw_meta,
            synced_at=now_utc,
        )
        db.add(act)
        db.flush()
    else:
        act = existing
        act.strava_activity_id = strava_id
        act.name = name
        act.raw_sport_type = raw_sport
        act.activity_type = activity_type
        act.started_at = started_at
        act.started_at_local = started_at_local
        act.local_date = local_date
        act.timezone_name = timezone_name
        act.utc_offset_s = utc_offset_s
        act.distance_m = _opt_float(item.get("distance")) or 0.0
        act.elevation_gain_m = _opt_float(item.get("total_elevation_gain")) or 0.0
        act.elev_high_m = _opt_float(item.get("elev_high"))
        act.elev_low_m = _opt_float(item.get("elev_low"))
        act.moving_seconds = _opt_float(item.get("moving_time")) or 0.0
        act.elapsed_seconds = _opt_float(item.get("elapsed_time")) or 0.0
        act.avg_speed_mps = _opt_float(item.get("average_speed"))
        act.max_speed_mps = _opt_float(item.get("max_speed"))
        act.avg_hr_bpm = _opt_float(item.get("average_heartrate"))
        act.max_hr_bpm = _opt_float(item.get("max_heartrate"))
        act.avg_watts = _opt_float(item.get("average_watts"))
        act.weighted_watts = _opt_float(item.get("weighted_average_watts"))
        act.kilojoules = _opt_float(item.get("kilojoules"))
        act.avg_cadence = _opt_float(item.get("average_cadence"))
        act.suffer_score = _opt_float(item.get("suffer_score"))
        act.gear_id = gear_id
        if gear_name is not None:
            act.gear_name = gear_name
        act.is_commute = is_commute
        act.is_indoor_virtual = is_indoor_virtual
        act.is_private = is_private
        if primary_country is not None:
            act.primary_country = primary_country
        act.raw_metadata_json = raw_meta
        act.synced_at = now_utc

        if act.tile_precision != "full_stream":
            act.has_gps = has_gps
            act.start_lat = start_lat
            act.start_lon = start_lon
            act.end_lat = end_lat
            act.end_lon = end_lon
            act.min_lat = min_lat
            act.max_lat = max_lat
            act.min_lon = min_lon
            act.max_lon = max_lon
            act.summary_polyline = summary_polyline

    tiles_computed = False
    if act.tile_precision == "full_stream":
        # Never downgrade an activity already upgraded from full telemetry streams.
        tiles_computed = False
    elif has_gps and decoded_points:
        z14_tiles = rasterize_polyline_tiles(decoded_points, zoom=VAULT_EXPLORER_ZOOM)
        act.tile_count_z14 = _replace_activity_z14_tiles(
            db,
            vault_activity_id=act.id,
            user_id=user_id,
            tiles=z14_tiles,
        )
        act.tile_precision = "summary_polyline"
        tiles_computed = True
    else:
        if act.tile_count_z14 > 0:
            _replace_activity_z14_tiles(
                db,
                vault_activity_id=act.id,
                user_id=user_id,
                tiles=(),
            )
        act.tile_precision = "none"
        act.tile_count_z14 = 0

    unlinked_stage_ids = list(
        db.scalars(
            select(Stage.id)
            .join(Project, Stage.project_id == Project.id)
            .where(
                Project.owner_user_id == user_id,
                Stage.strava_activity_id == strava_id,
                Stage.vault_activity_id.is_(None),
            )
        ).all()
    )
    if unlinked_stage_ids:
        db.execute(
            update(Stage).where(Stage.id.in_(unlinked_stage_ids)).values(vault_activity_id=act.id)
        )

    db.flush()
    return UpsertActivityResult(
        vault_activity=act,
        created=created,
        has_gps=bool(act.has_gps),
        tiles_computed=tiles_computed,
    )


def delete_strava_vault_activity(
    db: Session,
    *,
    user_id: uuid.UUID,
    strava_activity_id: int,
) -> int:
    """Delete matching Strava VaultActivity rows, cascade tiles cleanly, and recompute new tiles."""
    matching = list(
        db.scalars(
            select(VaultActivity).where(
                VaultActivity.user_id == user_id,
                VaultActivity.strava_activity_id == strava_activity_id,
                VaultActivity.disconnected_at.is_(None),
            )
        ).all()
    )
    if not matching:
        return 0

    ids = [row.id for row in matching]
    db.execute(update(Stage).where(Stage.vault_activity_id.in_(ids)).values(vault_activity_id=None))
    db.execute(delete(VaultActivityTile).where(VaultActivityTile.vault_activity_id.in_(ids)))
    for row in matching:
        db.delete(row)
    db.flush()

    recompute_user_chronological_new_tiles(db, user_id)
    bump_user_vault_version(db, user_id)
    return len(ids)
