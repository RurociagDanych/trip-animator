"""Prepared stage artifacts and their database commit or rollback."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from trip_object_store import ObjectStore
from trip_telemetry import (
    DEFAULT_ACTIVITY_TYPE,
    ActivityType,
    ParsedTrack,
    normalize_activity_type,
)
from trip_telemetry.schemas import SilverTelemetrySummary

from trip_api.db import (
    Project,
    Stage,
)
from trip_api.schemas import (
    StageFormat,
)
from trip_api.services.photo_alignment import align_project_photos
from trip_api.services.serializers import _normalize_stage_format

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PreparedStageArtifacts:
    stage_id: uuid.UUID
    etl_version: int
    full_sha256: str
    bronze_key: str
    silver_key: str
    lod_key: str
    chart_key: str
    events_key: str
    summary: SilverTelemetrySummary
    parsed: ParsedTrack

    @property
    def uploaded_keys(self) -> tuple[str, ...]:
        return (
            self.bronze_key,
            self.silver_key,
            self.lod_key,
            self.chart_key,
            self.events_key,
        )


@dataclass(frozen=True, slots=True)
class PreparedSplitArtifacts:
    part1_id: uuid.UUID
    part2_id: uuid.UUID
    etl_version: int
    source_silver_key: str
    source_trim_start_s: float | None
    source_trim_end_s: float | None
    part1_silver_key: str
    part1_lod_gz: bytes
    part1_chart_gz: bytes
    part1_events_bytes: bytes | None
    part2_silver_key: str
    part2_lod_key: str
    part2_chart_key: str
    part2_events_key: str
    part1_summary: SilverTelemetrySummary
    part2_summary: SilverTelemetrySummary
    part1_started_at: datetime | None
    part2_started_at: datetime | None


class CommitOutcome(StrEnum):
    """What a fresh read says about a commit that raised."""

    COMMITTED = "committed"
    NOT_COMMITTED = "not_committed"
    UNKNOWN = "unknown"


def resolve_failed_commit(
    db: Session, stage_id: uuid.UUID, *, new_silver_key: str, error: BaseException
) -> CommitOutcome:
    """Tell whether a commit that raised still landed, by re-reading the stage's Silver key.

    A lost acknowledgement leaves the server-side commit in place, so callers must not delete
    the new Silver object on the error alone. A failed read returns UNKNOWN: keep every object
    and leave it to the orphan sweep.
    """
    try:
        db.rollback()
        current_key = db.scalar(select(Stage.silver_object_key).where(Stage.id == stage_id))
    except Exception:
        logger.warning(
            "Could not tell whether the commit for stage %s landed; keeping its Silver objects",
            stage_id,
            exc_info=True,
        )
        return CommitOutcome.UNKNOWN
    finally:
        try:
            db.rollback()
        except Exception:
            logger.debug("Rollback after the commit outcome read failed", exc_info=True)
    if current_key == new_silver_key:
        logger.warning(
            "Commit for stage %s raised but landed; treating it as committed",
            stage_id,
            exc_info=error,
        )
        return CommitOutcome.COMMITTED
    return CommitOutcome.NOT_COMMITTED


def rollback_split_stage_artifacts(store: ObjectStore, prepared: PreparedSplitArtifacts) -> None:
    for key in (
        prepared.part1_silver_key,
        prepared.part2_silver_key,
        prepared.part2_lod_key,
        prepared.part2_chart_key,
        prepared.part2_events_key,
    ):
        try:
            store.delete(key)
        except Exception:
            logger.warning("Failed to rollback split object key %s", key)


def persist_prepared_stage(
    *,
    db: Session,
    store: ObjectStore,
    project: Project,
    prepared: PreparedStageArtifacts,
    source_type: Literal["gpx", "strava"],
    stage_name: str,
    day_index: int,
    activity_type: ActivityType = DEFAULT_ACTIVITY_TYPE,
    source_format: StageFormat | None = None,
    external_source_id: str | None = None,
    strava_activity_id: int | None = None,
    auto_align_photos: bool = True,
    max_stages_per_project: int | None = None,
) -> Stage:
    if db.get_bind().dialect.name == "postgresql":
        locked_project = db.scalar(
            select(Project).where(Project.id == project.id).with_for_update()
        )
        if locked_project is None:
            raise ValueError(f"Project {project.id} not found")

    if max_stages_per_project is not None:
        stage_count = int(
            db.scalar(select(func.count()).select_from(Stage).where(Stage.project_id == project.id))
            or 0
        )
        if stage_count >= max_stages_per_project:
            raise HTTPException(
                status_code=422,
                detail=f"Maximum of {max_stages_per_project} stages per project reached",
            )

    max_order = db.scalar(
        select(func.coalesce(func.max(Stage.stage_order), -1)).where(Stage.project_id == project.id)
    )
    next_order = int(max_order if max_order is not None else -1) + 1

    started_at: datetime | None = next(
        (pt.ts_utc for pt in prepared.parsed.points if pt.ts_utc is not None), None
    )

    resolved_activity = normalize_activity_type(activity_type, DEFAULT_ACTIVITY_TYPE)
    resolved_format = _normalize_stage_format(source_format, source_type)

    stage = Stage(
        id=prepared.stage_id,
        project_id=project.id,
        source_type=source_type,
        source_format=resolved_format,
        etl_version=prepared.etl_version,
        bronze_sha256=prepared.full_sha256,
        activity_type=resolved_activity,
        external_source_id=external_source_id,
        strava_activity_id=strava_activity_id,
        name=stage_name[:200],
        stage_order=next_order,
        day_index=day_index,
        bronze_object_key=prepared.bronze_key,
        silver_object_key=prepared.silver_key,
        started_at=started_at,
        point_count=prepared.summary.point_count,
        distance_m=prepared.summary.distance_m,
        elevation_gain_m=prepared.summary.elevation_gain_m,
        elevation_loss_m=prepared.summary.elevation_loss_m,
        moving_seconds=prepared.summary.moving_seconds,
        elapsed_seconds=prepared.summary.elapsed_seconds,
        has_timestamps=prepared.summary.has_timestamps,
        min_lat=prepared.summary.min_lat,
        max_lat=prepared.summary.max_lat,
        min_lon=prepared.summary.min_lon,
        max_lon=prepared.summary.max_lon,
        warnings_json=[w.model_dump(mode="json") for w in prepared.parsed.warnings],
    )
    db.add(stage)
    db.commit()
    db.refresh(stage)

    if auto_align_photos:
        try:
            align_project_photos(db, store, project.id, persist=True)
        except Exception as exc:
            logger.warning("Photo auto-alignment failed after stage ingest %s: %s", stage.id, exc)

    return stage
