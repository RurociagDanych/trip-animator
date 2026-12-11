"""ORM row to API schema converters."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_telemetry import (
    DEFAULT_ACTIVITY_TYPE,
    INTERNAL_SPEC_KEYS,
    normalize_activity_type,
)

from trip_api.db import (
    AuditEvent,
    OAuthConnection,
    Project,
    ProjectPhoto,
    RenderJob,
    Stage,
    User,
)
from trip_api.deps import ensure_utc
from trip_api.schemas import (
    AuditEventOut,
    PhotoMatchMethod,
    PhotoSourceType,
    ProjectOut,
    ProjectPhotoOut,
    PublicPhotoOut,
    PublicProjectOut,
    PublicStageOut,
    RenderJobOut,
    StageFormat,
    StageOut,
    UserOut,
)

logger = logging.getLogger(__name__)


def user_to_out(db: Session, user: User) -> UserOut:
    strava_conn = db.scalar(
        select(OAuthConnection.id).where(
            OAuthConnection.user_id == user.id,
            OAuthConnection.provider == "strava",
        )
    )
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name or user.email.split("@", 1)[0],
        strava_connected=strava_conn is not None,
        has_password=user.password_hash is not None,
    )


def _normalize_stage_format(raw: str | None, source_type: str) -> StageFormat:
    if raw in {"gpx", "fit", "tcx", "strava"}:
        return cast(StageFormat, raw)
    return "strava" if source_type == "strava" else "gpx"


def _compute_stage_ended_at(stage: Stage, started_at: datetime | None) -> datetime | None:
    if started_at is None:
        return None
    elapsed = float(stage.elapsed_seconds or 0.0)
    moving = float(stage.moving_seconds or 0.0)
    duration_s = elapsed if elapsed > 0 else (moving if moving > 0 else 0.0)
    if duration_s <= 0:
        return None
    return started_at + timedelta(seconds=duration_s)


def stage_to_out(stage: Stage) -> StageOut:
    source_type = cast(Literal["gpx", "strava"], stage.source_type)
    source_format = _normalize_stage_format(getattr(stage, "source_format", None), source_type)
    etl_version = int(getattr(stage, "etl_version", 1) or 1)
    activity_type = normalize_activity_type(stage.activity_type, DEFAULT_ACTIVITY_TYPE)
    started_at = ensure_utc(stage.started_at) if stage.started_at else None
    ended_at = _compute_stage_ended_at(stage, started_at)
    return StageOut(
        id=stage.id,
        project_id=stage.project_id,
        source_type=source_type,
        source_format=source_format,
        etl_version=etl_version,
        activity_type=activity_type,
        external_source_id=stage.external_source_id,
        strava_activity_id=stage.strava_activity_id,
        name=stage.name,
        stage_order=stage.stage_order,
        day_index=stage.day_index,
        trim_start_s=stage.trim_start_s,
        trim_end_s=stage.trim_end_s,
        started_at=started_at,
        ended_at=ended_at,
        point_count=stage.point_count,
        distance_m=stage.distance_m,
        elevation_gain_m=stage.elevation_gain_m,
        elevation_loss_m=stage.elevation_loss_m,
        moving_seconds=stage.moving_seconds,
        elapsed_seconds=stage.elapsed_seconds,
        has_timestamps=stage.has_timestamps,
        min_lat=stage.min_lat,
        max_lat=stage.max_lat,
        min_lon=stage.min_lon,
        max_lon=stage.max_lon,
        warnings=list(stage.warnings_json or []),
        created_at=ensure_utc(stage.created_at),
    )


def public_stage_to_out(stage: Stage) -> PublicStageOut:
    source_type = cast(Literal["gpx", "strava"], stage.source_type)
    source_format = _normalize_stage_format(getattr(stage, "source_format", None), source_type)
    activity_type = normalize_activity_type(stage.activity_type, DEFAULT_ACTIVITY_TYPE)
    started_at = ensure_utc(stage.started_at) if stage.started_at else None
    ended_at = _compute_stage_ended_at(stage, started_at)
    return PublicStageOut(
        id=stage.id,
        project_id=stage.project_id,
        source_type=source_type,
        source_format=source_format,
        activity_type=activity_type,
        name=stage.name,
        stage_order=stage.stage_order,
        day_index=stage.day_index,
        trim_start_s=stage.trim_start_s,
        trim_end_s=stage.trim_end_s,
        started_at=started_at,
        ended_at=ended_at,
        point_count=stage.point_count,
        distance_m=stage.distance_m,
        elevation_gain_m=stage.elevation_gain_m,
        elevation_loss_m=stage.elevation_loss_m,
        moving_seconds=stage.moving_seconds,
        elapsed_seconds=stage.elapsed_seconds,
        has_timestamps=stage.has_timestamps,
        min_lat=stage.min_lat,
        max_lat=stage.max_lat,
        min_lon=stage.min_lon,
        max_lon=stage.max_lon,
        created_at=ensure_utc(stage.created_at),
    )


def project_to_out(project: Project, stages: list[Stage]) -> ProjectOut:
    total_distance = sum(s.distance_m for s in stages)
    return ProjectOut(
        id=project.id,
        title=project.title,
        revision=project.revision,
        stage_count=len(stages),
        total_distance_m=round(total_distance, 2),
        settings=dict(project.settings_json or {}),
        share_enabled=bool(project.share_enabled),
        share_slug=project.share_slug,
        share_created_at=(
            ensure_utc(project.share_created_at) if project.share_created_at else None
        ),
        created_at=ensure_utc(project.created_at),
        updated_at=ensure_utc(project.updated_at),
    )


def photo_to_out(photo: ProjectPhoto) -> ProjectPhotoOut:
    source_type = cast(PhotoSourceType, photo.source_type)
    match_method = cast(PhotoMatchMethod, photo.match_method)
    return ProjectPhotoOut(
        id=photo.id,
        project_id=photo.project_id,
        stage_id=photo.stage_id,
        source_type=source_type,
        width=photo.width,
        height=photo.height,
        byte_size=photo.byte_size,
        content_hash=getattr(photo, "content_hash", None),
        caption=photo.caption,
        taken_at_utc=ensure_utc(photo.taken_at_utc) if photo.taken_at_utc else None,
        lat=photo.lat,
        lon=photo.lon,
        matched_lat=photo.matched_lat,
        matched_lon=photo.matched_lon,
        matched_progress=photo.matched_progress,
        match_method=match_method,
        camera_make_model=getattr(photo, "camera_make_model", None),
        exif_offset_s=int(getattr(photo, "exif_offset_s", 0) or 0),
        enabled=bool(photo.enabled),
        created_at=ensure_utc(photo.created_at),
    )


def public_photo_to_out(photo: ProjectPhoto) -> PublicPhotoOut:
    match_method = cast(PhotoMatchMethod, photo.match_method)
    return PublicPhotoOut(
        id=photo.id,
        width=photo.width,
        height=photo.height,
        caption=photo.caption,
        taken_at_utc=ensure_utc(photo.taken_at_utc) if photo.taken_at_utc else None,
        lat=photo.lat,
        lon=photo.lon,
        matched_lat=photo.matched_lat,
        matched_lon=photo.matched_lon,
        matched_progress=photo.matched_progress,
        match_method=match_method,
        enabled=bool(photo.enabled),
    )


def public_project_to_out(
    project: Project,
    stages: list[Stage],
    *,
    photos: list[ProjectPhoto] | None = None,
    latest_render_id: uuid.UUID | None = None,
) -> PublicProjectOut:
    total_distance = sum(s.distance_m for s in stages)
    return PublicProjectOut(
        id=project.id,
        title=project.title,
        stage_count=len(stages),
        total_distance_m=round(total_distance, 2),
        settings=dict(project.settings_json or {}),
        stages=[public_stage_to_out(s) for s in stages],
        photos=[public_photo_to_out(p) for p in (photos or []) if p.enabled],
        has_rendered_video=latest_render_id is not None,
        latest_render_id=latest_render_id,
        created_at=ensure_utc(project.created_at),
        updated_at=ensure_utc(project.updated_at),
    )


def audit_event_to_out(event: AuditEvent) -> AuditEventOut:
    return AuditEventOut(
        id=event.id,
        project_id=event.project_id,
        event_type=event.event_type,
        metadata=dict(event.metadata_json or {}),
        created_at=ensure_utc(event.created_at),
    )


def render_job_to_out(job: RenderJob) -> RenderJobOut:
    return RenderJobOut(
        id=job.id,
        project_id=job.project_id,
        status=job.status,
        progress_pct=job.progress_pct,
        attempt_count=job.attempt_count,
        credits_charged=int(getattr(job, "credits_charged", 0) or 0),
        # The pins are internal render data, not part of what the client asked for.
        spec={k: v for k, v in job.spec_json.items() if k not in INTERNAL_SPEC_KEYS},
        idempotency_key=job.idempotency_key,
        output_object_key=job.output_object_key,
        thumbnail_key=job.thumbnail_key,
        error_message=job.error_message,
        created_at=ensure_utc(job.created_at),
        updated_at=ensure_utc(job.updated_at),
    )
