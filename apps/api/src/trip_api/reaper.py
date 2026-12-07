"""Retention reaper for expired sessions, OAuth states, rate limits, and render artifacts."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from trip_object_store import ObjectStore
from trip_object_store import build_object_store as build_store_from_config
from trip_telemetry import chunk_manifest_key

from trip_api.config import Settings, object_store_config
from trip_api.db import (
    EmailVerificationToken,
    OAuthState,
    PasswordResetToken,
    RateLimitRecord,
    RenderJob,
    RenderJobChunk,
    SessionRecord,
    create_db_engine,
    create_session_factory,
)
from trip_api.deps import ensure_utc

logger = logging.getLogger(__name__)

_TERMINAL_RENDER_STATUSES = ("succeeded", "failed", "cancelled")
_MAX_RENDER_JOBS_PER_PASS = 1000


@dataclass(frozen=True, slots=True)
class _ExpiredRenderTarget:
    job_id: uuid.UUID
    keys: tuple[str, ...]
    chunk_indexes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ReapReport:
    """Summary counts produced by a retention reap pass."""

    sessions_deleted: int
    oauth_states_deleted: int
    rate_limits_deleted: int
    render_jobs_deleted: int
    blobs_deleted: int
    dry_run: bool = False
    verification_tokens_deleted: int = 0
    password_reset_tokens_deleted: int = 0


def build_object_store(cfg: Settings) -> ObjectStore:
    """Construct the configured ObjectStore backend."""
    return build_store_from_config(object_store_config(cfg))


def _delete_blob_safe(store: ObjectStore, key: str) -> tuple[bool, bool]:
    try:
        if not store.exists(key):
            return True, False
        store.delete(key)
        return True, True
    except FileNotFoundError:
        return True, False
    except Exception as exc:
        logger.warning("Failed to delete expired blob %r: %s", key, type(exc).__name__)
        return False, False


def reap_expired(
    db: Session,
    store: ObjectStore,
    *,
    now: datetime | None = None,
    render_retention_days: int = 7,
    rate_limit_retention_hours: int = 24,
    dry_run: bool = False,
    render_delete_batch_size: int = 50,
) -> ReapReport:
    """Delete expired sessions, OAuth states, stale rate limits, and expired render artifacts.

    Runs in phases so no database transaction stays open across object store I/O: a bounded
    snapshot of expired terminal render jobs is read first, small expired rows are deleted and
    committed, then each batch deletes blobs without a transaction and finally removes the
    snapshotted chunks and the jobs in one short transaction. That last step locks the job rows
    and re-checks the terminal status, so a job that was requeued or gained chunks after the
    snapshot is kept. A job whose blob delete failed is kept and retried on the next pass, as is
    any backlog beyond the per-pass cap.
    """
    if render_retention_days < 1:
        raise ValueError("render_retention_days must be >= 1")
    if rate_limit_retention_hours < 1:
        raise ValueError("rate_limit_retention_hours must be >= 1")

    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    render_cutoff = current_time - timedelta(days=render_retention_days)
    rate_limit_cutoff = current_time - timedelta(hours=rate_limit_retention_hours)

    expired_sessions_cond = SessionRecord.expires_at <= current_time
    expired_session_ids = select(SessionRecord.id).where(expired_sessions_cond)
    expired_oauth_cond = (OAuthState.expires_at <= current_time) | (
        OAuthState.session_id.in_(expired_session_ids)
    )
    expired_verification_cond = (EmailVerificationToken.expires_at <= current_time) | (
        EmailVerificationToken.used_at.is_not(None)
    )
    expired_password_reset_cond = (PasswordResetToken.expires_at <= current_time) | (
        PasswordResetToken.used_at.is_not(None)
    )
    stale_rate_limit_cond = RateLimitRecord.updated_at <= rate_limit_cutoff
    expired_render_cond = RenderJob.status.in_(_TERMINAL_RENDER_STATUSES) & (
        ((RenderJob.expires_at.is_not(None)) & (RenderJob.expires_at <= current_time))
        | (RenderJob.updated_at <= render_cutoff)
    )

    expired_jobs = list(
        db.execute(
            select(
                RenderJob.id,
                RenderJob.output_object_key,
                RenderJob.thumbnail_key,
                RenderJob.is_chunked,
            )
            .where(expired_render_cond)
            .order_by(RenderJob.id)
            .limit(_MAX_RENDER_JOBS_PER_PASS)
        ).all()
    )
    chunks_by_job: dict[uuid.UUID, list[tuple[int, str | None]]] = {}
    if expired_jobs:
        chunk_rows = db.execute(
            select(
                RenderJobChunk.render_job_id,
                RenderJobChunk.chunk_index,
                RenderJobChunk.chunk_object_key,
            ).where(RenderJobChunk.render_job_id.in_([job.id for job in expired_jobs]))
        ).all()
        for chunk_job_id, chunk_index, chunk_object_key in chunk_rows:
            chunks_by_job.setdefault(chunk_job_id, []).append((chunk_index, chunk_object_key))

    if dry_run:
        oauth_count = int(
            db.scalar(select(func.count()).select_from(OAuthState).where(expired_oauth_cond)) or 0
        )
        session_count = int(
            db.scalar(select(func.count()).select_from(SessionRecord).where(expired_sessions_cond))
            or 0
        )
        rate_limit_count = int(
            db.scalar(
                select(func.count()).select_from(RateLimitRecord).where(stale_rate_limit_cond)
            )
            or 0
        )
        verification_count = int(
            db.scalar(
                select(func.count())
                .select_from(EmailVerificationToken)
                .where(expired_verification_cond)
            )
            or 0
        )
        password_reset_count = int(
            db.scalar(
                select(func.count())
                .select_from(PasswordResetToken)
                .where(expired_password_reset_cond)
            )
            or 0
        )
        blob_count = sum(
            int(bool(job.output_object_key))
            + int(bool(job.thumbnail_key))
            + sum(1 for _, key in chunks_by_job.get(job.id, []) if key)
            for job in expired_jobs
        )
        return ReapReport(
            sessions_deleted=session_count,
            oauth_states_deleted=oauth_count,
            rate_limits_deleted=rate_limit_count,
            render_jobs_deleted=len(expired_jobs),
            blobs_deleted=blob_count,
            dry_run=True,
            verification_tokens_deleted=verification_count,
            password_reset_tokens_deleted=password_reset_count,
        )

    expired_targets = [
        _ExpiredRenderTarget(
            job_id=job.id,
            keys=tuple(
                key
                for key in (
                    job.output_object_key,
                    job.thumbnail_key,
                    chunk_manifest_key(job.id) if job.is_chunked else None,
                    *(key for _, key in chunks_by_job.get(job.id, []) if key),
                )
                if key
            ),
            chunk_indexes=tuple(index for index, _ in chunks_by_job.get(job.id, [])),
        )
        for job in expired_jobs
    ]

    oauth_res = cast(CursorResult[Any], db.execute(delete(OAuthState).where(expired_oauth_cond)))
    verification_res = cast(
        CursorResult[Any],
        db.execute(delete(EmailVerificationToken).where(expired_verification_cond)),
    )
    password_reset_res = cast(
        CursorResult[Any],
        db.execute(delete(PasswordResetToken).where(expired_password_reset_cond)),
    )
    session_res = cast(
        CursorResult[Any], db.execute(delete(SessionRecord).where(expired_sessions_cond))
    )
    rate_res = cast(
        CursorResult[Any], db.execute(delete(RateLimitRecord).where(stale_rate_limit_cond))
    )

    sessions_deleted = max(0, int(session_res.rowcount or 0))
    oauth_states_deleted = max(0, int(oauth_res.rowcount or 0))
    rate_limits_deleted = max(0, int(rate_res.rowcount or 0))
    verification_tokens_deleted = max(0, int(verification_res.rowcount or 0))
    password_reset_tokens_deleted = max(0, int(password_reset_res.rowcount or 0))

    db.commit()

    batch_size = max(1, render_delete_batch_size)
    blobs_deleted = 0
    jobs_deleted = 0

    for start in range(0, len(expired_targets), batch_size):
        batch = expired_targets[start : start + batch_size]
        reaped_job_ids: list[uuid.UUID] = []

        for target in batch:
            blob_ok = True
            for key in target.keys:
                ok, deleted = _delete_blob_safe(store, key)
                if not ok:
                    blob_ok = False
                elif deleted:
                    blobs_deleted += 1
            if blob_ok:
                reaped_job_ids.append(target.job_id)

        if reaped_job_ids:
            still_terminal = list(
                db.scalars(
                    select(RenderJob.id)
                    .where(
                        RenderJob.id.in_(reaped_job_ids)
                        & RenderJob.status.in_(_TERMINAL_RENDER_STATUSES)
                    )
                    .order_by(RenderJob.id)
                    .with_for_update()
                ).all()
            )
            indexes_by_job = {t.job_id: t.chunk_indexes for t in batch}
            for job_id in still_terminal:
                if indexes_by_job[job_id]:
                    db.execute(
                        delete(RenderJobChunk).where(
                            RenderJobChunk.render_job_id == job_id,
                            RenderJobChunk.chunk_index.in_(indexes_by_job[job_id]),
                        )
                    )
            job_res = cast(
                CursorResult[Any],
                db.execute(
                    delete(RenderJob).where(
                        RenderJob.id.in_(still_terminal)
                        & RenderJob.status.in_(_TERMINAL_RENDER_STATUSES)
                        & ~select(RenderJobChunk.id)
                        .where(RenderJobChunk.render_job_id == RenderJob.id)
                        .exists()
                    )
                ),
            )
            jobs_deleted += max(0, int(job_res.rowcount or 0))
            db.commit()

    return ReapReport(
        sessions_deleted=sessions_deleted,
        oauth_states_deleted=oauth_states_deleted,
        rate_limits_deleted=rate_limits_deleted,
        render_jobs_deleted=jobs_deleted,
        blobs_deleted=blobs_deleted,
        dry_run=False,
        verification_tokens_deleted=verification_tokens_deleted,
        password_reset_tokens_deleted=password_reset_tokens_deleted,
    )


def run_reap(
    settings: Settings | None = None,
    *,
    dry_run: bool = False,
    render_retention_days: int | None = None,
    rate_limit_retention_hours: int | None = None,
    database_url: str | None = None,
) -> ReapReport:
    """Execute a retention reap pass using application settings and ObjectStore."""
    cfg = settings or Settings()
    resolved_url = database_url or cfg.database_url
    days = render_retention_days if render_retention_days is not None else cfg.render_retention_days
    hours = (
        rate_limit_retention_hours
        if rate_limit_retention_hours is not None
        else cfg.rate_limit_retention_hours
    )

    engine = create_db_engine(resolved_url, settings=cfg)
    session_factory = create_session_factory(engine)
    store = build_object_store(cfg)
    try:
        with session_factory() as db:
            return reap_expired(
                db,
                store,
                render_retention_days=days,
                rate_limit_retention_hours=hours,
                dry_run=dry_run,
            )
    finally:
        engine.dispose()
