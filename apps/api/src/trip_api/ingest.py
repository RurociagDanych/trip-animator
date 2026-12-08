"""Strava webhook IngestJob queue processor and deterministic Bronze -> Silver replay."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import ColumnElement, case, select
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.orm import Session
from trip_object_store import ObjectStore
from trip_telemetry import (
    CURRENT_ETL_VERSION,
    ParsedTrack,
    SilverTelemetrySummary,
    SummitNames,
    build_lod_cache_payload,
    build_silver_dataframe,
    build_stage_events_parquet,
    infer_activity_type_from_strava,
    parse_strava_streams,
    parse_track_with_timeout,
    write_silver_parquet,
)

from trip_api.config import Settings
from trip_api.db import IngestJob, OAuthConnection, Project, Stage, User, VaultActivity
from trip_api.deps import ensure_utc
from trip_api.reuse_preview import clear_reuse_verification, mark_reuse_verified
from trip_api.security import validate_outbound_url
from trip_api.services import (
    CommitOutcome,
    align_project_photos,
    build_stage_chart_cache_bytes,
    delete_objects_by_prefix,
    ingest_parsed_track,
    new_stage_silver_key,
    persist_or_delete_stage_chart_cache,
    persist_or_delete_stage_lod_cache,
    prepare_stage_artifacts,
    resolve_failed_commit,
    stage_chart_cache_key,
    stage_events_cache_key,
    stage_lod_cache_key,
    stage_timeline_cache_key,
    store_stage_events,
    write_audit_event,
)
from trip_api.strava_oauth import (
    StravaCredentialsUnsetError,
    StravaOAuthError,
    ensure_valid_strava_access_token,
)
from trip_api.summit_names import current_summit_names
from trip_api.vault_sync import (
    PreparedStageVaultGeometry,
    apply_strava_track_geometry,
    bump_user_vault_version,
    delete_strava_vault_activity,
    mirror_stage_to_vault,
    prepare_vault_geometry_from_parsed_track,
    recompute_user_chronological_new_tiles,
    upsert_strava_activity_to_vault,
)

logger = logging.getLogger(__name__)

_LEASE_SECONDS = 120
_DEFAULT_MAX_ATTEMPTS = 5
_RATE_LIMIT_BACKOFF_SECONDS = 60


class StravaUpstreamError(RuntimeError):
    """Raised when Strava upstream returns an unexpected status or redirect."""


def _default_sync_http_client() -> httpx.Client:
    return httpx.Client(timeout=15.0, follow_redirects=False)


def _coerce_utc_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt: datetime = ensure_utc(datetime.fromisoformat(text))
        return dt
    dt_val: datetime = ensure_utc(value)
    return dt_val


def _strava_sync_request(
    client_factory: Callable[[], httpx.Client],
    settings: Settings,
    method: str,
    path: str,
    **kwargs: Any,
) -> httpx.Response:
    base = settings.strava_api_base_url.rstrip("/")
    url = f"{base}{path}"
    validate_outbound_url(
        url,
        allowed_hosts=settings.strava_allowed_hosts,
        resolve_dns=True,
    )

    with client_factory() as client:
        try:
            resp = client.request(method, url, follow_redirects=False, **kwargs)
        except httpx.HTTPError as exc:
            logger.warning("Strava HTTP request failed: %s", type(exc).__name__)
            raise StravaUpstreamError("Strava upstream request failed") from exc

    if 300 <= resp.status_code < 400:
        raise StravaUpstreamError("Unexpected redirect from Strava upstream")
    return resp


def _find_existing_autosync_project(db: Session, user_id: uuid.UUID) -> Project | None:
    user_projects = list(
        db.scalars(
            select(Project)
            .where(Project.owner_user_id == user_id)
            .order_by(Project.created_at.asc())
        ).all()
    )
    for proj in user_projects:
        if (
            isinstance(proj.settings_json, dict)
            and proj.settings_json.get("strava_auto_sync") is True
        ):
            return proj
    for proj in user_projects:
        if proj.title == "Strava Auto-Sync":
            return proj
    return None


def _resolve_or_create_autosync_project(db: Session, user_id: uuid.UUID) -> Project:
    existing = _find_existing_autosync_project(db, user_id)
    if existing is not None:
        return existing

    project = Project(
        owner_user_id=user_id,
        title="Strava Auto-Sync",
        settings_json={"strava_auto_sync": True},
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _resolve_target_project_for_job(
    db: Session,
    user_id: uuid.UUID,
    payload_json: dict[str, object] | None,
) -> Project:
    if isinstance(payload_json, dict):
        raw_project_id = payload_json.get("project_id")
        if isinstance(raw_project_id, str):
            try:
                parsed_project_id = uuid.UUID(raw_project_id)
            except ValueError:
                parsed_project_id = None
            if parsed_project_id is not None:
                owned_project = db.scalar(
                    select(Project).where(
                        Project.id == parsed_project_id,
                        Project.owner_user_id == user_id,
                    )
                )
                if owned_project is not None:
                    return owned_project
    return _resolve_or_create_autosync_project(db, user_id)


def _refresh_access_token_if_needed(
    *,
    db: Session,
    conn: OAuthConnection,
    settings: Settings,
    user_id: uuid.UUID,
    client_factory: Callable[[], httpx.Client],
    current_time: datetime,
) -> str | None:
    try:
        return ensure_valid_strava_access_token(
            db=db,
            conn=conn,
            user_id=user_id,
            settings=settings,
            client_factory=client_factory,
            now=current_time,
        )
    except StravaCredentialsUnsetError:
        logger.warning(
            "Skipping Strava token refresh for connection %s: client credentials unset",
            conn.id,
        )
        return None
    except StravaOAuthError as exc:
        raise StravaUpstreamError(str(exc)) from exc


def _is_rate_limited(headers: Mapping[str, str]) -> bool:
    """Inspect Strava X-ReadRateLimit-* or X-RateLimit-* headers for backpressure."""
    lower = {k.lower(): v for k, v in headers.items()}
    usage_raw = lower.get("x-readratelimit-usage") or lower.get("x-ratelimit-usage")
    limit_raw = lower.get("x-readratelimit-limit") or lower.get("x-ratelimit-limit")
    if not usage_raw or not limit_raw:
        return False
    try:
        u_short, u_daily = (int(x.strip()) for x in usage_raw.split(",", 1))
        l_short, l_daily = (int(x.strip()) for x in limit_raw.split(",", 1))
        return (l_short > 0 and u_short >= int(l_short * 0.9)) or (
            l_daily > 0 and u_daily >= int(l_daily * 0.95)
        )
    except (ValueError, TypeError):
        return False


def cluster_activity_day_index(
    db: Session,
    project_id: uuid.UUID,
    started_at: datetime | None,
) -> int:
    """Assign a multi-day `day_index` (1..365) by clustering stage start calendar dates."""
    if started_at is None:
        return 1
    target_date = ensure_utc(started_at).date()
    existing = list(
        db.scalars(
            select(Stage)
            .where(Stage.project_id == project_id, Stage.started_at.is_not(None))
            .order_by(Stage.started_at.asc())
        ).all()
    )
    if not existing:
        return 1

    date_to_day: dict[date, int] = {}
    for st in existing:
        if st.started_at is not None:
            d = ensure_utc(st.started_at).date()
            date_to_day.setdefault(d, st.day_index)

    if target_date in date_to_day:
        return int(max(1, min(365, date_to_day[target_date])))

    first_date = min(date_to_day.keys())
    delta_days = int((target_date - first_date).days)
    if delta_days >= 0:
        return int(max(1, min(365, delta_days + 1)))
    return 1


def _eligible_ingest_condition(now: datetime) -> Any:
    return (
        (IngestJob.status == "queued")
        & (IngestJob.lease_expires_at.is_(None) | (IngestJob.lease_expires_at <= now))
    ) | (
        (IngestJob.status == "running")
        & IngestJob.lease_expires_at.is_not(None)
        & (IngestJob.lease_expires_at <= now)
    )


def reap_exhausted_ingest_jobs(
    db: Session,
    *,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    now: datetime | None = None,
) -> int:
    """Transition eligible poison IngestJobs at or above `max_attempts` to `failed`."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    stmt = select(IngestJob).where(
        _eligible_ingest_condition(current_time),
        IngestJob.attempt_count >= max_attempts,
    )
    dialect = db.bind.dialect.name if db.bind is not None else ""
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    exhausted = list(db.scalars(stmt).all())
    for job in exhausted:
        job.status = "failed"
        job.lease_expires_at = None
        if not job.error_message:
            job.error_message = f"Exceeded maximum ingest attempts ({max_attempts})"
    if exhausted:
        db.commit()
    return len(exhausted)


def count_pending_ingest_jobs(
    db: Session,
    *,
    batch_size: int = 25,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    now: datetime | None = None,
) -> int:
    """Count eligible IngestJobs for dry-run reporting without mutating state."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    stmt = (
        select(IngestJob.id)
        .where(
            _eligible_ingest_condition(current_time),
            IngestJob.attempt_count < max_attempts,
        )
        .order_by(
            case((IngestJob.payload_json["kind"].as_string() == "library_enrichment", 1), else_=0),
            IngestJob.created_at.asc(),
        )
        .limit(batch_size)
    )
    return len(list(db.scalars(stmt).all()))


def _claim_ingest_jobs(
    db: Session,
    *,
    batch_size: int,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    now: datetime,
) -> list[IngestJob]:
    reap_exhausted_ingest_jobs(db, max_attempts=max_attempts, now=now)

    lease_until = now + timedelta(seconds=_LEASE_SECONDS)
    stmt = (
        select(IngestJob)
        .where(
            _eligible_ingest_condition(now),
            IngestJob.attempt_count < max_attempts,
        )
        .order_by(
            case((IngestJob.payload_json["kind"].as_string() == "library_enrichment", 1), else_=0),
            IngestJob.created_at.asc(),
        )
        .limit(batch_size)
    )
    dialect = db.bind.dialect.name if db.bind is not None else ""
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    jobs = list(db.scalars(stmt).all())
    for job in jobs:
        job.status = "running"
        job.attempt_count = int(job.attempt_count or 0) + 1
        job.lease_expires_at = lease_until
    if jobs:
        db.commit()
    return jobs


def _delete_stage_and_artifacts(db: Session, store: ObjectStore, stage: Stage) -> None:
    """Delete a stage row and commit, then remove its objects outside the row lock."""
    project_id = stage.project_id
    stage_id = stage.id
    bronze_key = stage.bronze_object_key
    keys = [
        stage.silver_object_key,
        stage_lod_cache_key(project_id, stage_id),
        stage_chart_cache_key(project_id, stage_id),
        stage_timeline_cache_key(project_id, stage_id),
        stage_events_cache_key(project_id, stage_id),
    ]
    db.delete(stage)
    db.flush()
    shared_bronze = db.scalar(
        select(Stage.id).where(Stage.bronze_object_key == bronze_key).limit(1)
    )
    if shared_bronze is None:
        keys.insert(0, bronze_key)
    db.commit()
    for key in keys:
        try:
            store.delete(key)
        except Exception:
            logger.warning("Failed deleting stage artifact %s", key)
    delete_objects_by_prefix(store, f"silver/{project_id}/{stage_id}")


def _catalog_target_is_current(
    db: Session,
    *,
    connection_id: uuid.UUID,
    owner_id: uuid.UUID,
    external_object_id: int,
    expected_id: uuid.UUID | None,
) -> bool:
    connection = db.scalar(
        select(OAuthConnection)
        .join(User, OAuthConnection.user_id == User.id)
        .where(
            OAuthConnection.id == connection_id,
            OAuthConnection.user_id == owner_id,
            OAuthConnection.provider == "strava",
            User.is_active.is_(True),
        )
        .execution_options(populate_existing=True)
        .with_for_update(of=OAuthConnection)
    )
    if connection is None:
        return False
    activity = db.scalar(
        select(VaultActivity)
        .where(
            VaultActivity.user_id == owner_id,
            VaultActivity.source_provider == "strava",
            VaultActivity.strava_activity_id == external_object_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if expected_id is not None and (activity is None or activity.id != expected_id):
        return False
    return activity is None or activity.disconnected_at is None


def process_pending_ingest_jobs(
    db: Session,
    store: ObjectStore,
    settings: Settings,
    *,
    batch_size: int = 25,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    retry_backoff_seconds: int = _RATE_LIMIT_BACKOFF_SECONDS,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Drain queued Strava webhook `ingest_jobs` honoring rate limits and multi-day clustering."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    client_factory = http_client_factory or _default_sync_http_client

    jobs = _claim_ingest_jobs(
        db,
        batch_size=batch_size,
        max_attempts=max_attempts,
        now=current_time,
    )
    succeeded = 0
    ignored = 0
    failed = 0
    deferred = 0

    throttled_owners: set[str] = set()

    for job in jobs:
        if job.external_owner_id in throttled_owners:
            job.status = "queued"
            job.attempt_count = max(0, int(job.attempt_count or 1) - 1)
            job.lease_expires_at = current_time + timedelta(seconds=retry_backoff_seconds)
            db.commit()
            deferred += 1
            continue

        conn = db.scalar(
            select(OAuthConnection)
            .join(User, OAuthConnection.user_id == User.id)
            .where(
                OAuthConnection.provider == "strava",
                OAuthConnection.external_athlete_id == job.external_owner_id,
                User.is_active.is_(True),
            )
        )
        if conn is None:
            job.status = "ignored"
            job.lease_expires_at = None
            job.error_message = "No active Strava OAuth connection for owner"
            db.commit()
            ignored += 1
            continue

        if job.event_type == "delete":
            deleted_vault_count = delete_strava_vault_activity(
                db,
                user_id=conn.user_id,
                strava_activity_id=job.external_object_id,
            )
            if deleted_vault_count > 0:
                write_audit_event(
                    db,
                    user_id=conn.user_id,
                    event_type="vault.strava_webhook_deleted",
                    metadata={
                        "strava_activity_id": job.external_object_id,
                        "deleted_count": deleted_vault_count,
                    },
                )
            job.status = "succeeded"
            job.lease_expires_at = None
            db.commit()
            succeeded += 1
            continue

        is_library_enrichment = job.payload_json.get("kind") == "library_enrichment"
        original = db.scalar(
            select(VaultActivity).where(
                VaultActivity.user_id == conn.user_id,
                VaultActivity.source_provider == "strava",
                VaultActivity.strava_activity_id == job.external_object_id,
            )
        )
        expected_catalog_id = original.id if original is not None else None
        if (original is not None and original.disconnected_at is not None) or (
            is_library_enrichment
            and (
                job.payload_json.get("owner_user_id") != str(conn.user_id)
                or expected_catalog_id is None
                or job.payload_json.get("catalog_activity_id") != str(expected_catalog_id)
            )
        ):
            job.status = "ignored"
            job.lease_expires_at = None
            job.error_message = "Catalog activity no longer eligible for enrichment"
            db.commit()
            ignored += 1
            continue
        owner_id, connection_id = conn.user_id, conn.id
        is_bulk_import = (
            isinstance(job.payload_json, dict)
            and job.payload_json.get("source") == "strava_bulk_import"
        )
        if is_bulk_import:
            existing_bulk_stage_id = db.scalar(
                select(Stage.id)
                .join(Project, Stage.project_id == Project.id)
                .where(
                    Project.owner_user_id == conn.user_id,
                    Stage.strava_activity_id == job.external_object_id,
                )
                .limit(1)
            )
            if existing_bulk_stage_id is not None:
                job.status = "succeeded"
                job.error_message = None
                job.lease_expires_at = None
                db.commit()
                succeeded += 1
                continue

        try:
            access_token = _refresh_access_token_if_needed(
                db=db,
                conn=conn,
                settings=settings,
                user_id=conn.user_id,
                client_factory=client_factory,
                current_time=current_time,
            )
            if access_token is None:
                job.status = "ignored"
                job.lease_expires_at = None
                job.error_message = "Strava client credentials unset"
                db.commit()
                ignored += 1
                continue

            db.commit()
            auth_headers = {"Authorization": f"Bearer {access_token}"}
            act_resp = _strava_sync_request(
                client_factory,
                settings,
                "GET",
                f"/api/v3/activities/{job.external_object_id}",
                headers=auth_headers,
            )
            if _is_rate_limited(act_resp.headers):
                throttled_owners.add(job.external_owner_id)
            if act_resp.status_code == 429:
                throttled_owners.add(job.external_owner_id)
                if int(job.attempt_count or 0) < max_attempts:
                    job.status = "queued"
                    job.lease_expires_at = current_time + timedelta(seconds=retry_backoff_seconds)
                    job.error_message = "Strava rate limit (429); retrying after backoff"
                    db.commit()
                    deferred += 1
                    continue
                raise StravaUpstreamError("Activity fetch rate limited (status=429)")
            if act_resp.status_code == 404:
                job.status = "ignored"
                job.lease_expires_at = None
                job.error_message = "Strava activity not found"
                db.commit()
                ignored += 1
                continue
            if act_resp.status_code != 200:
                raise StravaUpstreamError(f"Activity fetch failed (status={act_resp.status_code})")

            activity_json = act_resp.json()
            if not isinstance(activity_json, dict):
                raise ValueError("Malformed Strava activity JSON")
            if activity_json.get("id") != job.external_object_id:
                raise ValueError("Provider activity identity differs from the queued target")

            existing_stage = (
                None
                if not is_bulk_import
                else db.scalar(
                    select(Stage)
                    .join(Project, Stage.project_id == Project.id)
                    .where(
                        Project.owner_user_id == conn.user_id,
                        Stage.strava_activity_id == job.external_object_id,
                    )
                )
            )

            if not is_bulk_import and existing_stage is None:
                if not _catalog_target_is_current(
                    db,
                    connection_id=connection_id,
                    owner_id=owner_id,
                    external_object_id=job.external_object_id,
                    expected_id=expected_catalog_id,
                ):
                    job.status = "ignored"
                    job.lease_expires_at = None
                    db.commit()
                    ignored += 1
                    continue
                expected_catalog_id = upsert_strava_activity_to_vault(
                    db, user_id=owner_id, item=activity_json, now=current_time
                ).vault_activity.id
            db.commit()

            if not activity_json.get("start_latlng"):
                if not is_bulk_import:
                    if not _catalog_target_is_current(
                        db,
                        connection_id=connection_id,
                        owner_id=owner_id,
                        external_object_id=job.external_object_id,
                        expected_id=expected_catalog_id,
                    ):
                        job.status = "ignored"
                        job.lease_expires_at = None
                        db.commit()
                        ignored += 1
                        continue
                    upsert_res = upsert_strava_activity_to_vault(
                        db,
                        user_id=conn.user_id,
                        item=activity_json,
                        now=current_time,
                    )
                    activity = upsert_res.vault_activity
                    activity.bronze_object_key = None
                    activity.silver_object_key = None
                    activity.source_sha256 = None
                    activity.source_stage_id = None
                    clear_reuse_verification(activity)
                    apply_strava_track_geometry(
                        db,
                        activity,
                        PreparedStageVaultGeometry(summary_polyline=None, tiles_z14=frozenset()),
                        now=current_time,
                    )
                    recompute_user_chronological_new_tiles(db, conn.user_id)
                    bump_user_vault_version(db, conn.user_id)
                    job.status = "succeeded"
                    job.error_message = None
                    job.lease_expires_at = None
                    db.commit()
                    succeeded += 1
                    continue
                job.status = "ignored"
                job.lease_expires_at = None
                job.error_message = "Strava activity has no GPS stream"
                db.commit()
                ignored += 1
                continue

            streams_resp = _strava_sync_request(
                client_factory,
                settings,
                "GET",
                f"/api/v3/activities/{job.external_object_id}/streams",
                params={
                    "keys": (
                        "latlng,time,altitude,heartrate,cadence,watts,"
                        "velocity_smooth,grade_smooth,moving,temp,distance"
                    ),
                    "key_by_type": "true",
                },
                headers=auth_headers,
            )
            if _is_rate_limited(streams_resp.headers):
                throttled_owners.add(job.external_owner_id)
            if streams_resp.status_code == 429:
                throttled_owners.add(job.external_owner_id)
                if int(job.attempt_count or 0) < max_attempts:
                    job.status = "queued"
                    job.lease_expires_at = current_time + timedelta(seconds=retry_backoff_seconds)
                    job.error_message = "Strava streams rate limit (429); retrying after backoff"
                    db.commit()
                    deferred += 1
                    continue
                raise StravaUpstreamError("Streams fetch rate limited (status=429)")
            if streams_resp.status_code != 200:
                raise StravaUpstreamError(
                    f"Streams fetch failed (status={streams_resp.status_code})"
                )

            streams_json = streams_resp.json()
            if not isinstance(streams_json, dict):
                raise ValueError("Malformed Strava streams JSON")

            parsed = parse_strava_streams(
                streams_json,
                start_date=activity_json.get("start_date"),
                name=str(activity_json.get("name") or f"Strava {job.external_object_id}"),
            )
            vault_geom = prepare_vault_geometry_from_parsed_track(parsed)
            raw_bronze = json.dumps(
                {"activity": activity_json, "streams": streams_json},
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            raw_sport = activity_json.get("sport_type") or activity_json.get("type")
            resolved_activity = infer_activity_type_from_strava(
                str(raw_sport) if raw_sport is not None else None,
                parsed.name,
            )

            if not is_bulk_import and existing_stage is None:
                assert expected_catalog_id is not None
                artifacts = prepare_stage_artifacts(
                    store=store,
                    project_id=expected_catalog_id,
                    parsed=parsed,
                    raw_bronze_bytes=raw_bronze,
                    bronze_ext="json",
                    bronze_content_type="application/json",
                )
                if not _catalog_target_is_current(
                    db,
                    connection_id=connection_id,
                    owner_id=owner_id,
                    external_object_id=job.external_object_id,
                    expected_id=expected_catalog_id,
                ):
                    job.status = "ignored"
                    job.lease_expires_at = None
                    job.error_message = "Catalog lifecycle changed during enrichment"
                    db.commit()
                    for key in (
                        artifacts.bronze_key,
                        artifacts.silver_key,
                        artifacts.lod_key,
                        artifacts.chart_key,
                        artifacts.events_key,
                    ):
                        store.delete(key)
                    ignored += 1
                    continue
                upsert_res = upsert_strava_activity_to_vault(
                    db, user_id=owner_id, item=activity_json, now=current_time
                )
                vault_activity = upsert_res.vault_activity
                vault_activity.bronze_object_key = artifacts.bronze_key
                vault_activity.silver_object_key = artifacts.silver_key
                vault_activity.source_sha256 = artifacts.full_sha256
                vault_activity.source_stage_id = None
                # prepare_stage_artifacts stored and hashed these bytes, so no re-read is needed.
                mark_reuse_verified(vault_activity, current_time)
                apply_strava_track_geometry(db, vault_activity, vault_geom, now=current_time)
                recompute_user_chronological_new_tiles(db, conn.user_id)
                bump_user_vault_version(db, conn.user_id)
                write_audit_event(
                    db,
                    user_id=conn.user_id,
                    event_type="vault.strava_webhook_upserted",
                    metadata={
                        "vault_activity_id": str(vault_activity.id),
                        "strava_activity_id": job.external_object_id,
                        "event_type": job.event_type,
                    },
                )
                job.status = "succeeded"
                job.error_message = None
                job.lease_expires_at = None
                db.commit()
                succeeded += 1
                continue

            if existing_stage is not None:
                # Refresh the canonical Strava record, never the project stage:
                # that stage may have been renamed, trimmed, or split locally.
                mirror_stage_to_vault(
                    db,
                    user_id=conn.user_id,
                    stage=existing_stage,
                    geometry=vault_geom,
                    trusted_provider_geometry=True,
                    strava_activity_json=activity_json,
                    recompute_new_tiles=True,
                    now=current_time,
                )
                target_project_id = existing_stage.project_id
                stage_id_val = existing_stage.id
            else:
                target_project = _resolve_target_project_for_job(db, conn.user_id, job.payload_json)
                started_dt = _coerce_utc_datetime(activity_json.get("start_date"))
                day_idx = cluster_activity_day_index(db, target_project.id, started_dt)
                new_stage = ingest_parsed_track(
                    db=db,
                    store=store,
                    project=target_project,
                    parsed=parsed,
                    raw_bronze_bytes=raw_bronze,
                    bronze_ext="json",
                    bronze_content_type="application/json",
                    source_type="strava",
                    source_format="strava",
                    stage_name=parsed.name or f"Strava {job.external_object_id}",
                    day_index=day_idx,
                    activity_type=resolved_activity,
                    external_source_id=str(job.external_object_id),
                    strava_activity_id=job.external_object_id,
                    max_stages_per_project=settings.max_stages_per_project,
                )
                mirror_stage_to_vault(
                    db,
                    user_id=conn.user_id,
                    stage=new_stage,
                    geometry=vault_geom,
                    trusted_provider_geometry=True,
                    strava_activity_json=activity_json,
                    recompute_new_tiles=True,
                    now=current_time,
                )
                target_project_id = target_project.id
                stage_id_val = new_stage.id

            align_project_photos(db, store, target_project_id)
            write_audit_event(
                db,
                user_id=conn.user_id,
                project_id=target_project_id,
                event_type="stage.strava_webhook_ingested",
                metadata={
                    "stage_id": str(stage_id_val),
                    "strava_activity_id": job.external_object_id,
                    "event_type": job.event_type,
                },
            )
            job.status = "succeeded"
            job.error_message = None
            job.lease_expires_at = None
            db.commit()
            succeeded += 1
        except Exception as exc:
            db.rollback()
            job_row = db.get(IngestJob, job.id)
            if job_row is not None:
                job_row.status = "failed"
                job_row.error_message = f"{type(exc).__name__}: {exc}"[:500]
                job_row.lease_expires_at = None
                db.commit()
            failed += 1

    return {
        "claimed": len(jobs),
        "succeeded": succeeded,
        "ignored": ignored,
        "failed": failed,
        "deferred": deferred,
    }


@dataclass(frozen=True, slots=True)
class _StageArtifacts:
    """Everything one replay produces, held in memory until all objects are written."""

    silver_object_key: str
    silver_parquet: bytes
    events_parquet: bytes | None
    summit_names: SummitNames
    chart_gz: bytes
    lod_gz: bytes | None
    summary: SilverTelemetrySummary
    warnings: list[dict[str, object]]
    source_format: str
    bronze_sha256: str


def _parse_bronze_for_replay(stage: Stage, raw_bronze: bytes) -> ParsedTrack:
    if stage.source_type == "strava" or stage.source_format == "strava":
        payload = json.loads(raw_bronze.decode("utf-8"))
        act = payload.get("activity") if isinstance(payload, dict) else {}
        streams = payload.get("streams") if isinstance(payload, dict) else payload
        if not isinstance(streams, (Mapping, list)):
            raise ValueError("Invalid Strava Bronze streams payload")
        return parse_strava_streams(
            streams,
            start_date=act.get("start_date") if isinstance(act, dict) else None,
            name=stage.name,
        )
    hint = stage.source_format if stage.source_format in ("gpx", "fit", "tcx") else None
    return parse_track_with_timeout(
        raw_bronze, format_hint=hint, filename=stage.bronze_object_key, stitch_tracks=True
    )


def _build_stage_artifacts(
    stage: Stage,
    raw_bronze: bytes,
    *,
    target_etl_version: int,
) -> _StageArtifacts:
    """Parse Bronze and build every Silver object in memory; touches neither store nor DB."""
    parsed = _parse_bronze_for_replay(stage, raw_bronze)
    df, summary = build_silver_dataframe(
        parsed,
        trip_id=str(stage.project_id),
        stage_id=str(stage.id),
        trim_start_s=stage.trim_start_s,
        trim_end_s=stage.trim_end_s,
    )
    new_silver_key = new_stage_silver_key(
        stage.project_id, stage.id, previous_key=stage.silver_object_key
    )
    with tempfile.TemporaryDirectory(prefix="trip_replay_") as tmpdir:
        tmp_path = Path(tmpdir)
        pq_path = write_silver_parquet(df, tmp_path / f"{stage.id}.parquet")
        events_path = tmp_path / f"{stage.id}_events.parquet"
        names = current_summit_names()
        build_stage_events_parquet(
            pq_path,
            events_path,
            stage_id=str(stage.id),
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            summit_names=names,
            silver_object_key=new_silver_key,
            etl_version=target_etl_version,
        )
        chart_gz = build_stage_chart_cache_bytes(
            pq_path,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=new_silver_key,
            etl_version=target_etl_version,
        )
        silver_parquet = pq_path.read_bytes()
        events_parquet = events_path.read_bytes() if events_path.exists() else None

    active_df = df.filter(~df.get_column("is_trimmed")) if "is_trimmed" in df.columns else df
    active_tuples = [
        (float(lat), float(lon), int(seg))
        for lat, lon, seg in zip(
            active_df.get_column("lat").to_list(),
            active_df.get_column("lon").to_list(),
            active_df.get_column("segment_idx").to_list(),
            strict=True,
        )
    ]
    lod_gz = (
        build_lod_cache_payload(
            active_tuples,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=new_silver_key,
            etl_version=target_etl_version,
        )
        if active_tuples
        else None
    )

    warnings: list[dict[str, object]] = [w.model_dump(mode="json") for w in parsed.warnings]
    split_exclusion: dict[str, object] = {"code": "vault_canonical_excluded_split_segment"}
    if (
        any(
            warning.get("code") == "vault_canonical_excluded_split_segment"
            for warning in (stage.warnings_json or [])
            if isinstance(warning, dict)
        )
        and split_exclusion not in warnings
    ):
        warnings.append(split_exclusion)
    return _StageArtifacts(
        silver_object_key=new_silver_key,
        silver_parquet=silver_parquet,
        events_parquet=events_parquet,
        summit_names=names,
        chart_gz=chart_gz,
        lod_gz=lod_gz,
        summary=summary,
        warnings=warnings,
        source_format=parsed.source_format,
        bronze_sha256=hashlib.sha256(raw_bronze).hexdigest(),
    )


def _write_stage_artifacts(store: ObjectStore, stage: Stage, artifacts: _StageArtifacts) -> None:
    """Write the built objects: Silver to its rotated key first, then the stage's cache keys."""
    store.put_bytes(
        artifacts.silver_object_key,
        artifacts.silver_parquet,
        content_type="application/vnd.apache.parquet",
    )
    if artifacts.events_parquet is not None:
        store_stage_events(
            store, stage.project_id, stage.id, artifacts.events_parquet, artifacts.summit_names
        )
    persist_or_delete_stage_chart_cache(store, stage, artifacts.chart_gz)
    if artifacts.lod_gz is not None:
        persist_or_delete_stage_lod_cache(store, stage, artifacts.lod_gz)


def _apply_stage_artifacts(
    stage: Stage, artifacts: _StageArtifacts, *, target_etl_version: int
) -> None:
    """Copy the replay result onto the stage row; the caller commits."""
    summary = artifacts.summary
    if stage.source_type != "strava" and stage.source_format != "strava":
        stage.source_format = artifacts.source_format
    stage.silver_object_key = artifacts.silver_object_key
    stage.bronze_sha256 = artifacts.bronze_sha256
    stage.etl_version = target_etl_version
    stage.point_count = summary.point_count
    stage.distance_m = summary.distance_m
    stage.elevation_gain_m = summary.elevation_gain_m
    stage.elevation_loss_m = summary.elevation_loss_m
    stage.moving_seconds = summary.moving_seconds
    stage.elapsed_seconds = summary.elapsed_seconds
    stage.has_timestamps = summary.has_timestamps
    stage.min_lat = summary.min_lat
    stage.max_lat = summary.max_lat
    stage.min_lon = summary.min_lon
    stage.max_lon = summary.max_lon
    stage.warnings_json = artifacts.warnings
    clear_silver_replay_failure(stage)


# Only deterministic failures count (infrastructure faults are deferred, not counted), so the
# limit just has to absorb a flaky parse: a corrupt Bronze file fails the same way every time.
SILVER_REPLAY_MAX_ATTEMPTS = 3
# Wall-clock limit of the Airflow replay task (`execution_timeout` in the DAG). One run handles
# up to a batch of stages, so it needs well over the per-parse timeout.
SILVER_REPLAY_EXECUTION_TIMEOUT = timedelta(minutes=30)
# A stage stays leased as long as a DAG run may last plus a margin, so a run killed by the
# timeout has stopped (the margin covers the kill and the final write) before its lease lets
# another runner in. The CLI has no such bound: a runner that outlives its lease is fenced by
# the lease check under the row lock (`replay_one_stage`), not by this timing.
SILVER_REPLAY_LEASE = SILVER_REPLAY_EXECUTION_TIMEOUT + timedelta(minutes=5)
# Five minutes gives a restarting store time to come back; doubling up to six hours keeps a long
# outage from being probed every run while still retrying several times a day. The run already
# stops at the first infrastructure failure, so a probe costs one request.
SILVER_REPLAY_BACKOFF_BASE = timedelta(minutes=5)
SILVER_REPLAY_BACKOFF_CAP = timedelta(hours=6)
# Deferrals are never capped, so a fault of the worker itself (a MemoryError on one huge stage)
# would retry forever and unseen. At the six-hour cap eight deferrals are about two days, long
# enough for any real outage to have ended, so from there each deferral logs a warning.
SILVER_REPLAY_DEFERRAL_WARNING_THRESHOLD = 8
_ERROR_SUMMARY_MAX_CHARS = 300
_PATH_RE = re.compile(r"(?<![\w:])/[^\s'\"]+")


def silver_replay_backoff(deferrals: int) -> timedelta:
    """Return the wait after the `deferrals`-th consecutive infrastructure failure."""
    doublings = min(max(deferrals - 1, 0), 16)
    return min(SILVER_REPLAY_BACKOFF_CAP, SILVER_REPLAY_BACKOFF_BASE * (1 << doublings))


def is_infrastructure_error(exc: BaseException) -> bool:
    """Return whether an error in a read or write phase is an outage rather than bad data.

    Database errors count when the connection is the problem (`OperationalError`,
    `InterfaceError`, an invalidated connection); `IntegrityError` and other statement errors
    are data errors.

    A missing Bronze object is permanent and therefore not infrastructure, even though
    `FileNotFoundError` is an `OSError`.
    """
    if isinstance(exc, FileNotFoundError):
        return False
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        return True
    return isinstance(
        exc,
        (
            OSError,
            BotoCoreError,
            ClientError,
            httpx.TransportError,
            OperationalError,
            InterfaceError,
        ),
    )


def _is_replay_outage(exc: BaseException, *, phase: str) -> bool:
    """Return whether a replay failure is a fault of the environment, not of the stage's data.

    While building, the code only parses and transforms bytes already in memory, so the data
    can fail with `TrackParseError`, `ValueError` or decode errors, all deterministic. An
    `OSError` there (disk full while writing the temp files, no descriptors or memory to start
    the parser) or a `MemoryError` is a limit of this worker and would hit healthy stages too.
    """
    if phase == "build":
        return isinstance(exc, (OSError, MemoryError))
    return is_infrastructure_error(exc)


def silver_replay_candidate_clause(
    target_etl_version: int, now: datetime, *, include_dead_lettered: bool = False
) -> ColumnElement[bool]:
    """Return the filter for stages that still need a replay at `target_etl_version`.

    A stage qualifies when it is below the target version or has no Bronze hash, unless it was
    dead-lettered at this or a newer ETL version, is waiting out an infrastructure backoff or is
    leased by a running replay. With `include_dead_lettered` (operator override) dead-lettered
    and backed-off stages qualify too; a leased stage never does.
    DAG, CLI and the re-check under the row lock all use this one clause so they never disagree
    about what is pending.
    """
    needs_replay = (Stage.etl_version < target_etl_version) | Stage.bronze_sha256.is_(None)
    not_leased = Stage.silver_replay_leased_until.is_(None) | (
        Stage.silver_replay_leased_until <= now
    )
    if include_dead_lettered:
        return needs_replay & not_leased
    not_dead_lettered = Stage.silver_replay_dead_lettered_at.is_(None) | (
        Stage.silver_replay_failed_etl_version < target_etl_version
    )
    backoff_over = Stage.silver_replay_next_attempt_at.is_(None) | (
        Stage.silver_replay_next_attempt_at <= now
    )
    return needs_replay & not_dead_lettered & backoff_over & not_leased


def summarize_replay_error(exc: BaseException) -> str:
    """Return a short single-line error summary with filesystem paths redacted."""
    text = _PATH_RE.sub("<path>", " ".join(f"{type(exc).__name__}: {exc}".split()))
    return text[:_ERROR_SUMMARY_MAX_CHARS]


def clear_silver_replay_failure(stage: Stage) -> None:
    """Reset the failure bookkeeping of a stage after a successful replay."""
    stage.silver_replay_attempts = 0
    stage.silver_replay_last_error = None
    stage.silver_replay_failed_etl_version = None
    stage.silver_replay_dead_lettered_at = None
    stage.silver_replay_next_attempt_at = None
    stage.silver_replay_deferrals = 0
    stage.silver_replay_leased_until = None


def _needs_no_replay(stage: Stage, target_etl_version: int) -> bool:
    return stage.etl_version >= target_etl_version and stage.bronze_sha256 is not None


def _defer_locked(
    stage: Stage, exc: BaseException, *, target_etl_version: int, now: datetime
) -> None:
    """Refund the leased attempt and schedule a retry after an infrastructure failure."""
    if _needs_no_replay(stage, target_etl_version):
        return
    stage.silver_replay_attempts = max(stage.silver_replay_attempts - 1, 0)
    stage.silver_replay_deferrals += 1
    stage.silver_replay_next_attempt_at = now + silver_replay_backoff(stage.silver_replay_deferrals)
    stage.silver_replay_last_error = summarize_replay_error(exc)
    stage.silver_replay_leased_until = None
    if stage.silver_replay_deferrals >= SILVER_REPLAY_DEFERRAL_WARNING_THRESHOLD:
        logger.warning(
            "Silver replay of stage %s has been deferred %d times (last: %s); "
            "check the worker and the stage instead of waiting for it to pass",
            stage.id,
            stage.silver_replay_deferrals,
            stage.silver_replay_last_error,
        )


def _dead_letter_locked(
    stage: Stage, db: Session, *, error_class: str, target_etl_version: int
) -> None:
    stage.silver_replay_dead_lettered_at = datetime.now(UTC)
    stage.silver_replay_leased_until = None
    write_audit_event(
        db,
        user_id=None,
        project_id=stage.project_id,
        event_type="platform.silver_replay_dead_lettered",
        metadata={
            "stage_id": str(stage.id),
            "error_class": error_class,
            "attempts": stage.silver_replay_attempts,
            "target_etl_version": target_etl_version,
        },
    )


def _record_failure_locked(
    stage: Stage, db: Session, exc: BaseException, *, target_etl_version: int
) -> bool:
    """Record a failure of the replay the caller holds the lease of; return True on dead-letter.

    The attempt was counted when the lease was taken, so this only stores the error and
    dead-letters the stage once the attempts reach the limit. The audit event therefore fires
    exactly once, on the transition. The caller has the row locked and has verified the lease.
    """
    stage.silver_replay_last_error = summarize_replay_error(exc)
    stage.silver_replay_leased_until = None
    if stage.silver_replay_attempts < SILVER_REPLAY_MAX_ATTEMPTS:
        return False
    _dead_letter_locked(
        stage, db, error_class=type(exc).__name__, target_etl_version=target_etl_version
    )
    return True


@dataclass(frozen=True, slots=True)
class ReplayOperator:
    """Who runs a replay by hand; recorded when an operator clears a dead letter."""

    os_user: str
    actor: str | None = None


@dataclass(frozen=True, slots=True)
class _Lease:
    stage: Stage
    until: datetime


def _lock_stage(db: Session, stage_id: uuid.UUID) -> Stage | None:
    """Lock the stage row `FOR NO KEY UPDATE`.

    Deleters still wait, but foreign-key writes to the stage (photo alignment, weather and
    vault rows) take only `FOR KEY SHARE`, which this mode does not conflict with.
    """
    return db.scalars(
        select(Stage)
        .where(Stage.id == stage_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).one_or_none()


def _holds_lease(stage: Stage, lease: _Lease) -> bool:
    held = stage.silver_replay_leased_until
    return held is not None and ensure_utc(held) == lease.until


def _clear_for_operator(
    db: Session,
    stage: Stage,
    *,
    target_etl_version: int,
    operator: ReplayOperator | None,
) -> None:
    """Drop the dead letter and backoff of a stage the operator asked to replay anyway.

    A stage whose attempts reached the limit without ever being reported is cleared and audited
    like a dead letter: `_acquire_lease` would dead-letter it on the spot otherwise.
    """
    was_dead_lettered = stage.silver_replay_dead_lettered_at is not None
    crash_looped = stage.silver_replay_attempts >= SILVER_REPLAY_MAX_ATTEMPTS
    if (
        not was_dead_lettered
        and stage.silver_replay_attempts == 0
        and stage.silver_replay_next_attempt_at is None
    ):
        return
    clear_silver_replay_failure(stage)
    if was_dead_lettered or crash_looped:
        write_audit_event(
            db,
            user_id=None,
            project_id=stage.project_id,
            event_type="platform.silver_replay_dead_letter_cleared",
            metadata={
                "stage_id": str(stage.id),
                "target_etl_version": target_etl_version,
                "os_user": operator.os_user if operator else None,
                "actor": operator.actor if operator else None,
            },
        )


def _acquire_lease(
    db: Session,
    stage_id: uuid.UUID,
    *,
    target_etl_version: int,
    include_dead_lettered: bool = False,
    operator: ReplayOperator | None = None,
) -> _Lease | Literal["dead_lettered"] | None:
    """Take the stage in a short committed transaction; count the attempt before any work.

    Returns None when the stage is not (or no longer) a candidate or another runner holds it.
    A stage whose counted attempts already reached the limit crashed or hung in earlier runs
    without reporting, so it is dead-lettered here instead of being run again.

    With `include_dead_lettered` the operator override is applied here, to the one stage being
    leased, and not up front to everything that matches: a run that stops early then leaves the
    stages it never reached dead-lettered. Clearing a dead letter is audited with the operator.
    """
    now = datetime.now(UTC)
    stage = db.scalars(
        select(Stage)
        .where(
            Stage.id == stage_id,
            silver_replay_candidate_clause(
                target_etl_version, now, include_dead_lettered=include_dead_lettered
            ),
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if stage is None:
        db.rollback()
        return None
    if include_dead_lettered:
        _clear_for_operator(db, stage, target_etl_version=target_etl_version, operator=operator)
    failed_version = stage.silver_replay_failed_etl_version
    if failed_version is not None and failed_version < target_etl_version:
        stage.silver_replay_attempts = 0
        stage.silver_replay_dead_lettered_at = None
    stage.silver_replay_failed_etl_version = max(failed_version or 0, target_etl_version)
    if stage.silver_replay_attempts >= SILVER_REPLAY_MAX_ATTEMPTS:
        stage.silver_replay_last_error = "Replay did not finish in earlier runs (crash or timeout)"
        _dead_letter_locked(
            stage, db, error_class="ReplayInterrupted", target_etl_version=target_etl_version
        )
        db.commit()
        return "dead_lettered"
    stage.silver_replay_attempts += 1
    lease = _Lease(stage, now + SILVER_REPLAY_LEASE)
    stage.silver_replay_leased_until = lease.until
    db.commit()
    return lease


def _defer_stage(
    db: Session,
    stage_id: uuid.UUID,
    exc: BaseException,
    leased: _Lease,
    *,
    target_etl_version: int,
) -> bool:
    """Lock the stage row in a fresh transaction and apply `_defer_locked`; commits.

    Returns False without touching the row when our lease is gone: an expired runner would
    otherwise refund the attempt of the runner that took the stage over and clear its lease.
    A dead-lettered stage is left alone for the same reason.

    If the database itself is down here, the deferral cannot be recorded: the lease stays
    until it expires and the attempt stays counted. That is the same outcome as a crash, so
    repeated database outages can still dead-letter a stage as `ReplayInterrupted`; an
    operator clears it with `--include-dead-lettered`.
    """
    stage = _lock_stage(db, stage_id)
    if stage is None or not _holds_lease(stage, leased) or stage.silver_replay_dead_lettered_at:
        db.rollback()
        return False
    _defer_locked(stage, exc, target_etl_version=target_etl_version, now=datetime.now(UTC))
    db.commit()
    return True


def _dead_lettered_clause(target_etl_version: int) -> ColumnElement[bool]:
    needs_replay = (Stage.etl_version < target_etl_version) | Stage.bronze_sha256.is_(None)
    return (
        needs_replay
        & Stage.silver_replay_dead_lettered_at.is_not(None)
        & (Stage.silver_replay_failed_etl_version >= target_etl_version)
    )


def select_dead_lettered_stage_ids(
    db: Session,
    target_etl_version: int,
    *,
    project_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Return ids of stages that need a replay but are excluded because they are dead-lettered."""
    stmt = select(Stage.id).where(_dead_lettered_clause(target_etl_version))
    if project_id is not None:
        stmt = stmt.where(Stage.project_id == project_id)
    if stage_id is not None:
        stmt = stmt.where(Stage.id == stage_id)
    return list(db.scalars(stmt.order_by(Stage.created_at.asc())).all())


@dataclass(frozen=True, slots=True)
class StageReplayResult:
    """Outcome of replaying one stage; `project_id` is None when the stage was skipped."""

    outcome: Literal["replayed", "skipped", "failed", "dead_lettered", "deferred"]
    project_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class SilverReplaySummary:
    """Counters of one replay run over a list of candidate stages."""

    candidate_count: int
    replayed_count: int
    failed_count: int
    dead_lettered_count: int
    deferred_count: int = 0


def select_waiting_stage_ids(
    db: Session,
    target_etl_version: int,
    *,
    project_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
    include_dead_lettered: bool = False,
) -> list[uuid.UUID]:
    """Return ids of stages that need a replay but are held back by a backoff or a lease.

    Dead-lettered stages are reported separately (`select_dead_lettered_stage_ids`).
    """
    now = datetime.now(UTC)
    held_back = Stage.silver_replay_leased_until > now
    if not include_dead_lettered:
        held_back = held_back | (Stage.silver_replay_next_attempt_at > now)
    needs_replay = (Stage.etl_version < target_etl_version) | Stage.bronze_sha256.is_(None)
    stmt = select(Stage.id).where(
        needs_replay,
        held_back,
        ~_dead_lettered_clause(target_etl_version),
    )
    if project_id is not None:
        stmt = stmt.where(Stage.project_id == project_id)
    if stage_id is not None:
        stmt = stmt.where(Stage.id == stage_id)
    return list(db.scalars(stmt.order_by(Stage.created_at.asc())).all())


def select_silver_replay_candidate_ids(
    db: Session,
    target_etl_version: int,
    *,
    project_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
    limit: int | None = None,
    include_dead_lettered: bool = False,
) -> list[uuid.UUID]:
    """Return ids of stages pending replay; ids only so no ORM state goes stale.

    Stages with fewer infrastructure deferrals come first, oldest first within a tie. A stage
    whose own object keeps failing (permissions, object state) is deferred over and over and
    would otherwise sit at the head of the batch and, because a run stops at the first
    deferral, keep every stage behind it from being replayed.
    """
    stmt = select(Stage.id).where(
        silver_replay_candidate_clause(
            target_etl_version, datetime.now(UTC), include_dead_lettered=include_dead_lettered
        )
    )
    if project_id is not None:
        stmt = stmt.where(Stage.project_id == project_id)
    if stage_id is not None:
        stmt = stmt.where(Stage.id == stage_id)
    stmt = stmt.order_by(Stage.silver_replay_deferrals.asc(), Stage.created_at.asc())
    if limit is not None:
        stmt = stmt.limit(limit)
    return list(db.scalars(stmt).all())


def replay_one_stage(
    db: Session,
    store: ObjectStore,
    stage_id: uuid.UUID,
    *,
    target_etl_version: int,
    include_dead_lettered: bool = False,
    operator: ReplayOperator | None = None,
) -> StageReplayResult:
    """Replay one stage from Bronze; DAG and CLI both call this.

    The stage is leased first, in a short committed transaction that also counts the attempt
    (`_acquire_lease`). No row lock is held while the work runs, so a slow parse never blocks
    other writers; other runners skip the stage until the lease expires. A crash, hang or
    OOM therefore leaves the attempt counted and the stage is dead-lettered after
    `SILVER_REPLAY_MAX_ATTEMPTS` such runs, without parsing it again.

    The work has two phases: every artifact (Silver parquet, events, chart, LOD) is built in
    memory first without any lock, then the row is locked (`FOR NO KEY UPDATE`), the lease verified
    and the objects written, and that lock is held until the commit. A runner whose stage
    was deleted or whose lease expired therefore never writes, and a deleter waits for the
    write phase instead of racing it. SQLite has no row locks, so there a stage deleted
    during the write phase is detected afterwards and its objects are removed again.
    A failure while building never touches the store. Silver is written to a fresh rotated key
    (`silver/{project_id}/{stage_id}_<hex8>.parquet`), derived caches are stamped with
    `(new_silver_key, target_etl_version)`, and `stage.silver_object_key` switches atomically
    under the `Stage FOR NO KEY UPDATE` lock (preserving the project-before-stage lock order
    with edits). Any pre-commit failure rolls back the row and best-effort deletes the
    uncommitted new Silver key. The superseded old Silver key is deleted best-effort only after
    `db.commit()` (logged on error). A hard crash (SIGKILL/OOM) between Silver upload and
    commit, or a failed post-commit delete of the old key, can leave an unreferenced Silver
    parquet until swept by delete-path prefix sweeps or the daily maintenance orphan cleanup.

    Deterministic failures (parse, build, missing Bronze) keep the counted attempt and, at the
    limit, dead-letter the stage. Infrastructure failures refund it and schedule a retry with
    backoff instead: `is_infrastructure_error` while reading or writing, and an `OSError` or
    `MemoryError` while building (`_is_replay_outage`), because those are limits of this
    worker, not of the stage. Commits or rolls back the caller's session.

    A deadlock or lock timeout (`OperationalError`) while leasing or recording a result is
    reported as `deferred` with no attempt counted, so the run stops like on any outage.

    The lease outlasts the DAG task's execution timeout (`SILVER_REPLAY_LEASE`), but the CLI
    is not time-bounded; a CLI run slower than the lease loses the stage to another runner and
    is fenced off at the write phase. The parser child of a timed-out parse may keep running
    after its stage was given up (`parse_track_with_timeout`), which is an open risk.

    Under the write lock the keys, trim and project of the row are compared with what the build
    started from; after a split or trim edit the result is dropped, the attempt refunded and the
    stage reported as skipped, so a later run builds it again. Leases only coordinate
    replay runners with each other. The stage update (trim) and split endpoints build without
    locks, then take the same row lock (project first) and compare the stage with what they
    built from, answering 409 on a change, so an edit and a replay of one stage cannot both
    apply. Row locks do not exist on SQLite, so there an edit between the check and the commit
    is not detected.
    """
    try:
        leased = _acquire_lease(
            db,
            stage_id,
            target_etl_version=target_etl_version,
            include_dead_lettered=include_dead_lettered,
            operator=operator,
        )
    except OperationalError as exc:
        logger.warning("Could not lease stage %s for replay: %s", stage_id, exc)
        db.rollback()
        return StageReplayResult("deferred")
    if leased is None:
        return StageReplayResult("skipped")
    if leased == "dead_lettered":
        return StageReplayResult("dead_lettered", _project_of(db, stage_id))
    stage = leased.stage
    project_id = stage.project_id
    snapshot = _replay_inputs(stage)
    old_silver_key = stage.silver_object_key
    new_silver_key: str | None = None
    cache_keys = _replay_cache_keys(stage)
    wrote_new_silver = False
    committing = False
    replay_committed = False
    phase = "read"
    try:
        raw_bronze = store.get_bytes(stage.bronze_object_key)
        phase = "build"
        artifacts = _build_stage_artifacts(stage, raw_bronze, target_etl_version=target_etl_version)
        phase = "write"
        locked = _lock_stage(db, stage_id)
        if locked is None or not _holds_lease(locked, leased):
            db.rollback()
            return StageReplayResult("skipped")
        if _replay_inputs(locked) != snapshot:
            locked.silver_replay_attempts = max(locked.silver_replay_attempts - 1, 0)
            locked.silver_replay_leased_until = None
            db.commit()
            return StageReplayResult("skipped")
        old_silver_key = locked.silver_object_key
        new_silver_key = artifacts.silver_object_key
        cache_keys = _replay_cache_keys(locked)
        wrote_new_silver = True
        _write_stage_artifacts(store, locked, artifacts)
        if not _stage_exists(db, stage_id):
            db.rollback()
            _discard_replay_objects(store, [new_silver_key, *cache_keys])
            return StageReplayResult("skipped")
        try:
            with db.begin_nested():
                _apply_stage_artifacts(locked, artifacts, target_etl_version=target_etl_version)
        except Exception as exc:
            if is_infrastructure_error(exc):
                raise
            logger.warning("Applying the replay of stage %s failed: %s", stage_id, exc)
            dead_lettered = _record_failure_locked(
                locked, db, exc, target_etl_version=target_etl_version
            )
            db.commit()
            if new_silver_key != old_silver_key:
                _delete_replay_object(store, new_silver_key, "uncommitted replay Silver object")
            return StageReplayResult("dead_lettered" if dead_lettered else "failed", project_id)
        committing = True
        db.commit()
        replay_committed = True
    except Exception as exc:
        logger.warning("Bronze->Silver replay failed for stage %s: %s", stage_id, exc)
        db.rollback()
        owns_new_silver = (
            wrote_new_silver
            and not replay_committed
            and new_silver_key is not None
            and new_silver_key != old_silver_key
        )
        if owns_new_silver and committing:
            assert new_silver_key is not None
            outcome = resolve_failed_commit(db, stage_id, new_silver_key=new_silver_key, error=exc)
            if outcome is CommitOutcome.COMMITTED:
                _delete_replay_object(store, old_silver_key, "superseded replay Silver object")
                return StageReplayResult("replayed", project_id)
            owns_new_silver = outcome is CommitOutcome.NOT_COMMITTED
        if owns_new_silver:
            assert new_silver_key is not None
            _delete_replay_object(store, new_silver_key, "uncommitted replay Silver object")
        if phase == "write":
            try:
                stage_exists = _stage_exists(db, stage_id)
            except (OperationalError, InterfaceError) as check_exc:
                logger.warning(
                    "Could not check whether stage %s still exists after replay failure: %s",
                    stage_id,
                    check_exc,
                    exc_info=True,
                )
                db.rollback()
                return StageReplayResult("deferred", project_id)
            if not stage_exists:
                _discard_replay_objects(store, cache_keys)
                return StageReplayResult("skipped")
        try:
            if _is_replay_outage(exc, phase=phase):
                if not _defer_stage(
                    db, stage_id, exc, leased, target_etl_version=target_etl_version
                ):
                    return StageReplayResult("skipped")
                return StageReplayResult("deferred", project_id)
            locked = _lock_stage(db, stage_id)
            if locked is None or not _holds_lease(locked, leased):
                db.rollback()
                return StageReplayResult("skipped")
            dead_lettered = _record_failure_locked(
                locked, db, exc, target_etl_version=target_etl_version
            )
            db.commit()
        except OperationalError as lock_exc:
            # A deadlock or lock timeout against a stage or project delete: the outcome cannot
            # be recorded, so the lease and counted attempt stay, as after a crash.
            logger.warning("Could not record the replay result of stage %s: %s", stage_id, lock_exc)
            db.rollback()
            return StageReplayResult("deferred", project_id)
        return StageReplayResult("dead_lettered" if dead_lettered else "failed", project_id)
    if new_silver_key is not None and old_silver_key != new_silver_key:
        _delete_replay_object(store, old_silver_key, "superseded replay Silver object")
    return StageReplayResult("replayed", project_id)


def _replay_inputs(stage: Stage) -> tuple[object, ...]:
    """Return what the build depends on, to tell whether the stage was edited meanwhile."""
    return (
        stage.silver_object_key,
        stage.bronze_object_key,
        stage.trim_start_s,
        stage.trim_end_s,
        stage.project_id,
    )


def _replay_cache_keys(stage: Stage) -> list[str]:
    """Return fixed cache keys a replay writes for the stage, read before the row can vanish."""
    return [
        stage_events_cache_key(stage.project_id, stage.id),
        stage_chart_cache_key(stage.project_id, stage.id),
        stage_lod_cache_key(stage.project_id, stage.id),
    ]


def _delete_replay_object(store: ObjectStore, key: str, what: str) -> None:
    """Best-effort delete of one replay object, logging on failure without raising."""
    try:
        store.delete(key)
    except Exception:
        logger.warning("Failed deleting %s %s", what, key, exc_info=True)


def _stage_exists(db: Session, stage_id: uuid.UUID) -> bool:
    return db.scalar(select(Stage.id).where(Stage.id == stage_id)) is not None


def _discard_replay_objects(store: ObjectStore, keys: Sequence[str]) -> None:
    """Best-effort delete of objects a replay wrote for a stage that was deleted meanwhile.

    The deleter already removed its objects, so what the replay wrote afterwards would stay
    behind as orphaned private GPS data.
    """
    for key in keys:
        try:
            store.delete(key)
        except Exception:
            logger.warning("Failed deleting orphaned replay object %s", key, exc_info=True)


def _project_of(db: Session, stage_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(select(Stage.project_id).where(Stage.id == stage_id))


def _align_project_photos_safely(db: Session, store: ObjectStore, project_id: uuid.UUID) -> None:
    try:
        align_project_photos(db, store, project_id)
    except Exception:
        db.rollback()
        logger.warning(
            "Photo alignment after Silver replay failed for project %s", project_id, exc_info=True
        )


def replay_silver_stages(
    db: Session,
    store: ObjectStore,
    stage_ids: Sequence[uuid.UUID],
    *,
    target_etl_version: int,
    include_dead_lettered: bool = False,
    operator: ReplayOperator | None = None,
) -> SilverReplaySummary:
    """Replay the given stages one by one, align photos per project, audit the run.

    Photos are aligned right after the last stage of a project was handled, not at the end of
    the run: stages are committed one by one and never selected again, so alignment deferred
    to the end would be lost for good if the run died later. `align_project_photos` reads every
    Silver parquet of the project and commits on its own, which is why it runs once per project
    and not once per stage. An alignment failure is logged and does not fail the run; it is not
    retried, because the stages it covers are no longer selected.

    Residual gap: a crash, timeout or infrastructure stop in the middle of a project loses the
    alignment of that project, because its already replayed stages are committed and never
    selected again. Closing it would need a per-project "needs alignment" marker; there is
    none, and the photos can be re-aligned by hand.

    `include_dead_lettered` is the operator override of the CLI: dead-lettered and backed-off
    stages are selected by the caller and each is cleared at the moment it is leased, so only
    the stages this run actually reaches lose their dead letter.

    Stops at the first infrastructure failure: the store or database is probably down, so the
    remaining stages would fail the same way and each would be pushed into backoff for nothing.
    """
    db.rollback()
    project_of = {
        sid: pid
        for sid, pid in db.execute(
            select(Stage.id, Stage.project_id).where(Stage.id.in_(stage_ids))
        ).all()
    }
    pending: dict[uuid.UUID, int] = {}
    for owner in project_of.values():
        pending[owner] = pending.get(owner, 0) + 1
    db.rollback()

    replayed = failed = dead_lettered = deferred = 0
    touched_projects: set[uuid.UUID] = set()
    for stage_id in stage_ids:
        result = replay_one_stage(
            db,
            store,
            stage_id,
            target_etl_version=target_etl_version,
            include_dead_lettered=include_dead_lettered,
            operator=operator,
        )
        project_id = project_of.get(stage_id)
        if result.outcome in ("replayed", "dead_lettered") and project_id is not None:
            touched_projects.add(project_id)
        if result.outcome == "replayed":
            replayed += 1
        elif result.outcome in ("failed", "dead_lettered"):
            failed += 1
            dead_lettered += result.outcome == "dead_lettered"
        elif result.outcome == "deferred":
            deferred += 1
            break
        if project_id is not None:
            pending[project_id] -= 1
            if pending[project_id] == 0 and project_id in touched_projects:
                touched_projects.discard(project_id)
                _align_project_photos_safely(db, store, project_id)

    for touched in touched_projects:
        _align_project_photos_safely(db, store, touched)

    if replayed > 0 or dead_lettered > 0:
        write_audit_event(
            db,
            user_id=None,
            event_type="platform.silver_replayed",
            metadata={
                "target_etl_version": target_etl_version,
                "replayed_count": replayed,
                "failed_count": failed,
                "dead_lettered_count": dead_lettered,
                "deferred_count": deferred,
            },
        )
        db.commit()
    return SilverReplaySummary(len(stage_ids), replayed, failed, dead_lettered, deferred)


def replay_outdated_silver_stages(
    db: Session,
    store: ObjectStore,
    *,
    target_etl_version: int = CURRENT_ETL_VERSION,
    batch_size: int = 50,
    dry_run: bool = False,
) -> dict[str, int]:
    """Replay immutable Bronze -> Silver+caches for stages below `target_etl_version`.

    Selects at most `batch_size` stage ids and hands them to `replay_one_stage`; see there for
    the transaction and failure semantics. A failed stage is counted and, after
    `SILVER_REPLAY_MAX_ATTEMPTS` failures, dead-lettered (audit event
    `platform.silver_replay_dead_lettered`) and no longer selected. Counters reset when a replay
    succeeds, or when `target_etl_version` exceeds the version the stage failed under.
    """
    candidate_ids = select_silver_replay_candidate_ids(db, target_etl_version, limit=batch_size)
    if dry_run:
        return {
            "candidate_count": len(candidate_ids),
            "replayed_count": 0,
            "failed_count": 0,
            "dead_lettered_count": 0,
            "deferred_count": 0,
            "dry_run": 1,
        }
    summary = replay_silver_stages(db, store, candidate_ids, target_etl_version=target_etl_version)
    return {
        "candidate_count": summary.candidate_count,
        "replayed_count": summary.replayed_count,
        "failed_count": summary.failed_count,
        "dead_lettered_count": summary.dead_lettered_count,
        "deferred_count": summary.deferred_count,
        "dry_run": 0,
    }
