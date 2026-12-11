"""Matching project photos to stages by capture time and position."""

from __future__ import annotations

import logging
import uuid
from contextlib import ExitStack
from pathlib import Path

from sqlalchemy.orm import Session
from trip_object_store import ObjectStore
from trip_telemetry import (
    PhotoAlignmentInput,
    StageTrackInput,
    align_photos_to_stages,
)

# Resolved through the package at call time: it owns the `materialize` binding that tests patch
# and importing it here would be circular.
from trip_api import services
from trip_api.db import (
    ProjectPhoto,
    Stage,
)
from trip_api.deps import ensure_utc
from trip_api.services.repository import get_project_photos, get_project_stages

logger = logging.getLogger(__name__)


def align_project_photos(
    db: Session,
    store: ObjectStore,
    project_id: uuid.UUID,
    *,
    photo_ids: set[uuid.UUID] | None = None,
    override_offsets: dict[uuid.UUID, int] | None = None,
    persist: bool = True,
    materialized: list[tuple[Stage, Path]] | None = None,
) -> list[ProjectPhoto]:
    photos = get_project_photos(db, project_id)
    stages = get_project_stages(db, project_id)
    if not photos:
        return []

    target_photos = [
        p for p in photos if p.match_method != "manual" and (photo_ids is None or p.id in photo_ids)
    ]
    if not target_photos:
        return photos

    if not stages:
        for p in target_photos:
            p.stage_id = None
            p.matched_lat = None
            p.matched_lon = None
            p.matched_progress = None
            p.match_method = "unmatched"
        if persist:
            db.commit()
            for p in target_photos:
                db.refresh(p)
        return photos

    with ExitStack() as stack:
        pairs = (
            materialized
            if materialized is not None
            else stack.enter_context(services.materialize_silver_parquets(store, stages))
        )
        stage_inputs = [
            StageTrackInput(
                stage_id=str(st.id),
                stage_order=st.stage_order,
                parquet_path=pp,
                trim_start_s=st.trim_start_s,
                trim_end_s=st.trim_end_s,
            )
            for st, pp in pairs
        ]
        photo_inputs = [
            PhotoAlignmentInput(
                id=str(p.id),
                taken_at_utc=ensure_utc(p.taken_at_utc) if p.taken_at_utc else None,
                lat=p.lat,
                lon=p.lon,
                exif_offset_s=(
                    override_offsets[p.id]
                    if override_offsets and p.id in override_offsets
                    else int(getattr(p, "exif_offset_s", 0) or 0)
                ),
                camera_make_model=getattr(p, "camera_make_model", None),
                match_method=p.match_method,
                stage_id=str(p.stage_id) if p.stage_id else None,
                matched_lat=p.matched_lat,
                matched_lon=p.matched_lon,
                matched_progress=p.matched_progress,
            )
            for p in target_photos
        ]
        aligned = align_photos_to_stages(photo_inputs, stage_inputs)

    by_id = {uuid.UUID(res.photo_id): res for res in aligned}
    for p in target_photos:
        res = by_id.get(p.id)
        if res is None:
            continue
        p.stage_id = uuid.UUID(res.stage_id) if res.stage_id else None
        p.matched_lat = res.matched_lat
        p.matched_lon = res.matched_lon
        p.matched_progress = res.matched_progress
        p.match_method = res.match_method

    if persist:
        db.commit()
        for p in target_photos:
            db.refresh(p)
    return photos
