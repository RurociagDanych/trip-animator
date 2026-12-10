"""Mirroring Trip Animator stages into the Vault."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_telemetry import (
    DEFAULT_ACTIVITY_TYPE,
    normalize_activity_type,
)

from trip_api.db import (
    Project,
    Stage,
    VaultActivity,
)
from trip_api.deps import ensure_utc
from trip_api.vault.enrichment import upsert_strava_activity_to_vault
from trip_api.vault.state import bump_user_vault_version
from trip_api.vault.tiles import _replace_activity_z14_tiles, recompute_user_chronological_new_tiles
from trip_api.vault.types import (
    PreparedStageVaultGeometry,
)

logger = logging.getLogger(__name__)


def mirror_stage_to_vault(
    db: Session,
    *,
    user_id: uuid.UUID,
    stage: Stage,
    geometry: PreparedStageVaultGeometry | None = None,
    trusted_provider_geometry: bool = False,
    strava_activity_json: Mapping[str, Any] | None = None,
    recompute_new_tiles: bool = True,
    now: datetime | None = None,
) -> VaultActivity:
    """Mirror or upgrade a `Stage` into `vault_activities` and link `stage.vault_activity_id`."""
    now_utc = ensure_utc(now) if now is not None else datetime.now(UTC)

    vault_act: VaultActivity | None = None
    if stage.vault_activity_id is not None:
        vault_act = db.scalar(
            select(VaultActivity).where(
                VaultActivity.id == stage.vault_activity_id,
                VaultActivity.user_id == user_id,
            )
        )
    if vault_act is None and stage.strava_activity_id is not None:
        vault_act = db.scalar(
            select(VaultActivity).where(
                VaultActivity.user_id == user_id,
                VaultActivity.source_provider == "strava",
                VaultActivity.external_activity_id == str(stage.strava_activity_id),
            )
        )
    if vault_act is None and stage.strava_activity_id is None:
        vault_act = db.scalar(
            select(VaultActivity).where(
                VaultActivity.user_id == user_id,
                VaultActivity.source_provider == "stage",
                VaultActivity.external_activity_id == str(stage.id),
            )
        )
    if vault_act is None and stage.strava_activity_id is None:
        vault_act = db.scalar(
            select(VaultActivity).where(
                VaultActivity.user_id == user_id,
                VaultActivity.source_stage_id == stage.id,
            )
        )

    activity_existed = vault_act is not None
    # If Strava activity JSON is supplied, upsert metadata first (preserves local_date/gear).
    if strava_activity_json is not None and stage.strava_activity_id is not None:
        upsert_res = upsert_strava_activity_to_vault(
            db,
            user_id=user_id,
            item=strava_activity_json,
            now=now_utc,
        )
        vault_act = upsert_res.vault_activity

    if vault_act is not None and vault_act.disconnected_at is not None:
        stage.vault_activity_id = vault_act.id
        return vault_act

    geom = geometry or PreparedStageVaultGeometry(summary_polyline=None, tiles_z14=frozenset())
    # An already existing library activity is canonical source data. A project
    # stage may be trimmed, renamed, or split, so never mirror its metrics or
    # geometry back over that canonical record. A supplied provider track is
    # trusted source data and may upgrade canonical geometry independently.
    if activity_existed and vault_act is not None:
        if (trusted_provider_geometry or strava_activity_json is not None) and geom.tiles_z14:
            vault_act.has_gps = True
            if geom.summary_polyline is not None:
                vault_act.summary_polyline = geom.summary_polyline
            for field in (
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
                value = getattr(geom, field)
                if value is not None:
                    setattr(vault_act, field, value)
            vault_act.tile_count_z14 = _replace_activity_z14_tiles(
                db,
                vault_activity_id=vault_act.id,
                user_id=user_id,
                tiles=geom.tiles_z14,
            )
            vault_act.tile_precision = "full_stream"
            vault_act.synced_at = now_utc
        # A catalog-first Strava activity can be missing its local reusable
        # source pointer. Attach only an untrimmed, unsplit Strava import from
        # the same owner; project edits/copies are not canonical provenance.
        if (
            vault_act.source_stage_id is None
            and vault_act.user_id == user_id
            and vault_act.source_provider == "strava"
            and stage.source_type == "strava"
            and stage.strava_activity_id is not None
            and stage.external_source_id == str(stage.strava_activity_id)
            and vault_act.strava_activity_id == stage.strava_activity_id
            and vault_act.external_activity_id == str(stage.strava_activity_id)
            and strava_activity_json is not None
            and str(strava_activity_json.get("id")) == str(stage.strava_activity_id)
            and len(stage.bronze_sha256 or "") == 64
            and all(char in "0123456789abcdef" for char in stage.bronze_sha256 or "")
            and bool(stage.bronze_object_key)
            and bool(stage.silver_object_key)
            and stage.trim_start_s is None
            and stage.trim_end_s is None
            and not any(
                isinstance(warning, dict)
                and warning.get("code") == "vault_canonical_excluded_split_segment"
                for warning in (stage.warnings_json or [])
            )
            and (project := db.get(Project, stage.project_id)) is not None
            and project.owner_user_id == user_id
        ):
            vault_act.source_stage_id = stage.id
        stage.vault_activity_id = vault_act.id
        db.flush()
        if recompute_new_tiles:
            recompute_user_chronological_new_tiles(db, user_id)
            bump_user_vault_version(db, user_id)
        return vault_act

    resolved_started_at = (
        ensure_utc(stage.started_at)
        if stage.started_at is not None
        else (ensure_utc(stage.created_at) if stage.created_at is not None else now_utc)
    )
    resolved_activity_type = normalize_activity_type(stage.activity_type, DEFAULT_ACTIVITY_TYPE)

    has_gps = bool(geom.tiles_z14 or geom.summary_polyline)
    avg_speed_mps = (
        float(stage.distance_m) / float(stage.moving_seconds)
        if stage.moving_seconds and stage.moving_seconds > 0
        else None
    )

    if vault_act is None:
        source_provider = "strava" if stage.strava_activity_id is not None else "stage"
        external_id = (
            str(stage.strava_activity_id) if stage.strava_activity_id is not None else str(stage.id)
        )
        vault_act = VaultActivity(
            user_id=user_id,
            source_provider=source_provider,
            external_activity_id=external_id,
            strava_activity_id=stage.strava_activity_id,
            source_stage_id=stage.id,
            name=stage.name[:200],
            raw_sport_type=stage.source_format or stage.source_type,
            activity_type=resolved_activity_type,
            started_at=resolved_started_at,
            started_at_local=resolved_started_at.replace(tzinfo=None),
            local_date=resolved_started_at.date(),
            timezone_name=None,
            utc_offset_s=0,
            distance_m=float(stage.distance_m or 0.0),
            elevation_gain_m=float(stage.elevation_gain_m or 0.0),
            elevation_loss_m=float(stage.elevation_loss_m or 0.0),
            elev_high_m=geom.elev_high_m,
            elev_low_m=geom.elev_low_m,
            moving_seconds=float(stage.moving_seconds or 0.0),
            elapsed_seconds=float(stage.elapsed_seconds or 0.0),
            avg_speed_mps=avg_speed_mps,
            avg_hr_bpm=geom.avg_hr_bpm,
            max_hr_bpm=geom.max_hr_bpm,
            avg_watts=geom.avg_watts,
            has_gps=has_gps,
            start_lat=geom.start_lat,
            start_lon=geom.start_lon,
            end_lat=geom.end_lat,
            end_lon=geom.end_lon,
            min_lat=geom.min_lat if geom.min_lat is not None else stage.min_lat,
            max_lat=geom.max_lat if geom.max_lat is not None else stage.max_lat,
            min_lon=geom.min_lon if geom.min_lon is not None else stage.min_lon,
            max_lon=geom.max_lon if geom.max_lon is not None else stage.max_lon,
            summary_polyline=geom.summary_polyline,
            tile_precision="full_stream" if geom.tiles_z14 else "none",
            tile_count_z14=0,
            new_tiles_z14_count=0,
            bronze_object_key=stage.bronze_object_key,
            raw_metadata_json={
                "source_format": stage.source_format,
                "distance": float(stage.distance_m) if stage.distance_m is not None else None,
                "total_elevation_gain": (
                    float(stage.elevation_gain_m) if stage.elevation_gain_m is not None else None
                ),
                "moving_time": (
                    float(stage.moving_seconds) if stage.moving_seconds is not None else None
                ),
                "elapsed_time": (
                    float(stage.elapsed_seconds) if stage.elapsed_seconds is not None else None
                ),
            },
            synced_at=now_utc,
        )
        db.add(vault_act)
        db.flush()
    else:
        if vault_act.source_provider == "stage":
            vault_act.name = stage.name[:200]
            vault_act.activity_type = resolved_activity_type
            vault_act.started_at = resolved_started_at
            vault_act.started_at_local = resolved_started_at.replace(tzinfo=None)
            vault_act.local_date = resolved_started_at.date()
            vault_act.distance_m = float(stage.distance_m or 0.0)
            vault_act.elevation_gain_m = float(stage.elevation_gain_m or 0.0)
            vault_act.elevation_loss_m = float(stage.elevation_loss_m or 0.0)
            vault_act.moving_seconds = float(stage.moving_seconds or 0.0)
            vault_act.elapsed_seconds = float(stage.elapsed_seconds or 0.0)
            vault_act.avg_speed_mps = avg_speed_mps
            vault_act.bronze_object_key = stage.bronze_object_key
        if vault_act.source_stage_id is None:
            vault_act.source_stage_id = stage.id
        if geom.elev_high_m is not None:
            vault_act.elev_high_m = geom.elev_high_m
        if geom.elev_low_m is not None:
            vault_act.elev_low_m = geom.elev_low_m
        if geom.avg_hr_bpm is not None:
            vault_act.avg_hr_bpm = geom.avg_hr_bpm
        if geom.max_hr_bpm is not None:
            vault_act.max_hr_bpm = geom.max_hr_bpm
        if geom.avg_watts is not None:
            vault_act.avg_watts = geom.avg_watts
        if geom.summary_polyline is not None:
            vault_act.summary_polyline = geom.summary_polyline
        if geom.start_lat is not None:
            vault_act.start_lat = geom.start_lat
            vault_act.start_lon = geom.start_lon
        if geom.end_lat is not None:
            vault_act.end_lat = geom.end_lat
            vault_act.end_lon = geom.end_lon
        if geom.min_lat is not None:
            vault_act.min_lat = geom.min_lat
            vault_act.max_lat = geom.max_lat
            vault_act.min_lon = geom.min_lon
            vault_act.max_lon = geom.max_lon
        vault_act.synced_at = now_utc

    if geom.tiles_z14:
        vault_act.has_gps = True
        vault_act.tile_count_z14 = _replace_activity_z14_tiles(
            db,
            vault_activity_id=vault_act.id,
            user_id=user_id,
            tiles=geom.tiles_z14,
        )
        vault_act.tile_precision = "full_stream"
    elif vault_act.source_provider == "stage":
        _replace_activity_z14_tiles(
            db,
            vault_activity_id=vault_act.id,
            user_id=user_id,
            tiles=(),
        )
        vault_act.tile_precision = "none"
        vault_act.tile_count_z14 = 0

    stage.vault_activity_id = vault_act.id
    db.flush()

    if recompute_new_tiles:
        recompute_user_chronological_new_tiles(db, user_id)
        bump_user_vault_version(db, user_id)

    return vault_act
