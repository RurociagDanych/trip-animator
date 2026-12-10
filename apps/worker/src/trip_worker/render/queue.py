"""Postgres lease queue operations for render jobs and chunks."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from typing import Any

import psycopg
from trip_telemetry import (
    DEFAULT_ACTIVITY_TYPE,
    normalize_activity_type,
)

from trip_worker import runner as _runner
from trip_worker.config import WorkerSettings
from trip_worker.manifest import (
    PhotoRecord,
    StageRecord,
)
from trip_worker.render.log import logger
from trip_worker.render.models import (
    ClaimedChunk,
    ClaimedJob,
    DbConnection,
    _parse_spec_json,
    _parse_uuid,
)
from trip_worker.render.sql import (
    CANCEL_REMAINING_CHUNKS_SQL,
    CHECK_STATUS_SQL,
    CHUNK_HEARTBEAT_SQL,
    CLAIM_CHUNK_FOR_JOB_SQL,
    CLAIM_CHUNK_SQL,
    CLAIM_JOB_SQL,
    CLAIM_READY_FINALIZE_SQL,
    FAIL_CHUNKED_JOB_SQL,
    HEARTBEAT_SQL,
    INSERT_AUDIT_EVENT_SQL,
    INSERT_CHUNK_SQL,
    LOAD_PROJECT_PHOTOS_SQL,
    LOAD_PROJECT_SQL,
    LOAD_STAGES_SQL,
    MARK_FAILED_SQL,
    MARK_JOB_CHUNKED_SQL,
    MARK_SUCCEEDED_SQL,
    NOTIFY_RENDER_JOB_SQL,
    REAP_EXHAUSTED_CHUNKS_SQL,
    REAP_EXHAUSTED_SQL,
    REFUND_JOB_CREDITS_SQL,
)


def notify_render_job_event(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    status: str,
    progress_pct: int,
) -> None:
    payload = json.dumps(
        {
            "job_id": str(job_id),
            "status": status,
            "progress_pct": int(progress_pct),
        },
        separators=(",", ":"),
    )
    conn.execute(NOTIFY_RENDER_JOB_SQL, {"payload": payload})


def refund_render_job_credits(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    note: str = "Refund for failed local render",
) -> None:
    params = {
        "entry_id": uuid.uuid4(),
        "job_id": job_id,
        "idempotency_key": f"render_refund:{job_id}",
        "note": note[:280],
    }
    tx_fn = getattr(conn, "transaction", None)
    try:
        if callable(tx_fn):
            with tx_fn():
                conn.execute(REFUND_JOB_CREDITS_SQL, params)
        else:
            conn.execute(REFUND_JOB_CREDITS_SQL, params)
    except Exception as exc:
        logger.debug("Credit refund skipped for job %s: %s", job_id, exc)


def reap_exhausted_jobs(
    conn: DbConnection,
    *,
    max_attempts: int,
    settings: WorkerSettings | None = None,
) -> int:
    cur = conn.execute(REAP_EXHAUSTED_SQL, {"max_attempts": max_attempts})
    rows = cur.fetchall()
    reaped_for_cost: list[tuple[uuid.UUID, uuid.UUID]] = []
    for r in rows:
        jid = _parse_uuid(r[0])
        _runner.refund_render_job_credits(
            conn, job_id=jid, note="Refund for exhausted local render"
        )
        _runner.notify_render_job_event(
            conn,
            job_id=jid,
            status="failed",
            progress_pct=int(r[1]) if len(r) > 1 and r[1] is not None else 0,
        )
        if len(r) > 2 and r[2] is not None:
            reaped_for_cost.append((jid, _parse_uuid(r[2])))
    conn.commit()
    if reaped_for_cost:
        cfg = settings or WorkerSettings()
        for jid, pid in reaped_for_cost:
            try:
                _runner._record_job_cost_with_metrics_on_conn(
                    conn,
                    job_id=jid,
                    project_id=pid,
                    status="failed",
                    fallback_duration_ms=0,
                    fallback_chunks=1,
                    settings=cfg,
                )
            except Exception:
                logger.warning(
                    "Best-effort local render cost recording failed for reaped job %s",
                    jid,
                    exc_info=True,
                )
    return max(len(rows), max(0, int(cur.rowcount)))


def reap_exhausted_chunks(
    conn: DbConnection,
    *,
    max_attempts: int,
    settings: WorkerSettings | None = None,
) -> int:
    cur = conn.execute(REAP_EXHAUSTED_CHUNKS_SQL, {"max_attempts": max_attempts})
    rows = cur.fetchall()
    failed_parents: list[tuple[uuid.UUID, uuid.UUID]] = []
    if rows:
        failed_job_ids: set[uuid.UUID] = set()
        for r in rows:
            failed_job_ids.add(_parse_uuid(r[1]))
        for jid in failed_job_ids:
            parent_row = conn.execute(
                FAIL_CHUNKED_JOB_SQL,
                {
                    "job_id": jid,
                    "error_message": (
                        "Render chunk exceeded maximum retry attempts after lease expiration"
                    ),
                },
            ).fetchone()
            conn.execute(CANCEL_REMAINING_CHUNKS_SQL, {"job_id": jid})
            if parent_row is not None:
                _runner.refund_render_job_credits(
                    conn, job_id=jid, note="Refund for exhausted chunked render"
                )
                _runner.notify_render_job_event(
                    conn,
                    job_id=jid,
                    status="failed",
                    progress_pct=int(parent_row[3]) if parent_row[3] is not None else 0,
                )
                if len(parent_row) > 2 and parent_row[2] is not None:
                    failed_parents.append((jid, _parse_uuid(parent_row[2])))
    conn.commit()
    if failed_parents:
        cfg = settings or WorkerSettings()
        for jid, pid in failed_parents:
            try:
                _runner._record_job_cost_with_metrics_on_conn(
                    conn,
                    job_id=jid,
                    project_id=pid,
                    status="failed",
                    fallback_duration_ms=0,
                    fallback_chunks=1,
                    settings=cfg,
                )
            except Exception:
                logger.warning(
                    "Best-effort local render cost recording failed for reaped chunked job %s",
                    jid,
                    exc_info=True,
                )
    return max(len(rows), max(0, int(cur.rowcount)))


def claim_next_job(
    conn: DbConnection,
    *,
    max_attempts: int,
    lease_seconds: int,
) -> ClaimedJob | None:
    row = conn.execute(
        CLAIM_JOB_SQL,
        {"max_attempts": max_attempts, "lease_seconds": lease_seconds},
    ).fetchone()
    if row is None:
        conn.commit()
        return None
    job = ClaimedJob(
        id=_parse_uuid(row[0]),
        project_id=_parse_uuid(row[1]),
        owner_user_id=_parse_uuid(row[2]),
        spec_json=_parse_spec_json(row[3]),
        attempt_count=int(row[4]),
    )
    _runner.notify_render_job_event(conn, job_id=job.id, status="running", progress_pct=0)
    conn.commit()
    return job


def claim_next_chunk(
    conn: DbConnection,
    *,
    max_attempts: int,
    lease_seconds: int,
    job_id: uuid.UUID | None = None,
) -> ClaimedChunk | None:
    if job_id is not None:
        row = conn.execute(
            CLAIM_CHUNK_FOR_JOB_SQL,
            {"job_id": job_id, "max_attempts": max_attempts, "lease_seconds": lease_seconds},
        ).fetchone()
    else:
        row = conn.execute(
            CLAIM_CHUNK_SQL,
            {"max_attempts": max_attempts, "lease_seconds": lease_seconds},
        ).fetchone()
    conn.commit()
    if row is None:
        return None
    return ClaimedChunk(
        id=_parse_uuid(row[0]),
        render_job_id=_parse_uuid(row[1]),
        chunk_index=int(row[2]),
        start_frame=int(row[3]),
        end_frame=int(row[4]),
        preroll_frames=int(row[5]),
        attempt_count=int(row[6]),
    )


def update_job_progress(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    attempt_count: int,
    progress_pct: int,
    lease_seconds: int,
) -> bool:
    clamped = max(0, min(99, progress_pct))
    cur = conn.execute(
        HEARTBEAT_SQL,
        {
            "job_id": job_id,
            "attempt_count": attempt_count,
            "progress_pct": clamped,
            "lease_seconds": lease_seconds,
        },
    )
    row = cur.fetchone()
    if row is not None and str(row[0]) == "running":
        actual_pct = int(row[1]) if len(row) > 1 and row[1] is not None else clamped
        _runner.notify_render_job_event(
            conn, job_id=job_id, status="running", progress_pct=actual_pct
        )
        conn.commit()
        return True
    conn.commit()
    return False


def update_chunk_progress(
    conn: DbConnection,
    *,
    chunk_id: uuid.UUID,
    attempt_count: int,
    lease_seconds: int,
) -> bool:
    row = conn.execute(
        CHUNK_HEARTBEAT_SQL,
        {"chunk_id": chunk_id, "attempt_count": attempt_count, "lease_seconds": lease_seconds},
    ).fetchone()
    conn.commit()
    return row is not None and str(row[0]) == "running"


def is_job_cancelled(conn: DbConnection, *, job_id: uuid.UUID) -> bool:
    row = conn.execute(CHECK_STATUS_SQL, {"job_id": job_id}).fetchone()
    conn.commit()
    if row is None:
        return True
    return str(row[0]) == "cancelled"


def mark_job_succeeded(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    attempt_count: int,
    output_object_key: str,
    thumbnail_key: str,
    expires_at: datetime,
) -> bool:
    cur = conn.execute(
        MARK_SUCCEEDED_SQL,
        {
            "job_id": job_id,
            "attempt_count": attempt_count,
            "output_object_key": output_object_key,
            "thumbnail_key": thumbnail_key,
            "expires_at": expires_at,
        },
    )
    row = cur.fetchone()
    if row is not None:
        _runner.notify_render_job_event(conn, job_id=job_id, status="succeeded", progress_pct=100)
        conn.commit()
        return True
    conn.commit()
    return False


def mark_job_failed(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    attempt_count: int,
    error_message: str,
    max_attempts: int,
    fatal: bool = False,
) -> str | None:
    cur = conn.execute(
        MARK_FAILED_SQL,
        {
            "job_id": job_id,
            "attempt_count": attempt_count,
            "error_message": error_message[:1000],
            "max_attempts": max_attempts,
            "fatal": fatal,
        },
    )
    row = cur.fetchone()
    if row is not None:
        final_status = str(row[0])
        pct = int(row[1]) if len(row) > 1 and row[1] is not None else 0
        if final_status == "failed":
            _runner.refund_render_job_credits(conn, job_id=job_id)
        _runner.notify_render_job_event(conn, job_id=job_id, status=final_status, progress_pct=pct)
        conn.commit()
        return final_status
    conn.commit()
    return None


def load_project_title(conn: DbConnection, *, project_id: uuid.UUID) -> str:
    row = conn.execute(LOAD_PROJECT_SQL, {"project_id": project_id}).fetchone()
    conn.commit()
    if row is None:
        raise ValueError(f"Project {project_id} not found")
    return str(row[0])


def load_project_stages(conn: DbConnection, *, project_id: uuid.UUID) -> list[StageRecord]:
    rows = conn.execute(LOAD_STAGES_SQL, {"project_id": project_id}).fetchall()
    conn.commit()
    return [
        StageRecord(
            id=_parse_uuid(r[0]),
            project_id=_parse_uuid(r[1]),
            name=str(r[2]),
            stage_order=int(r[3]),
            day_index=int(r[4]),
            trim_start_s=float(r[5]) if r[5] is not None else None,
            trim_end_s=float(r[6]) if r[6] is not None else None,
            silver_object_key=str(r[7]),
            distance_m=float(r[8]),
            elevation_gain_m=float(r[9]),
            moving_seconds=float(r[10]),
            elapsed_seconds=float(r[11]),
            has_timestamps=bool(r[12]),
            activity_type=(
                normalize_activity_type(r[13], DEFAULT_ACTIVITY_TYPE)
                if len(r) > 13
                else DEFAULT_ACTIVITY_TYPE
            ),
        )
        for r in rows
    ]


def load_project_photos(conn: DbConnection, *, project_id: uuid.UUID) -> list[PhotoRecord]:
    rows = conn.execute(LOAD_PROJECT_PHOTOS_SQL, {"project_id": project_id}).fetchall()
    conn.commit()
    return [
        PhotoRecord(
            id=_parse_uuid(r[0]),
            project_id=_parse_uuid(r[1]),
            thumb_object_key=str(r[2]),
            width=int(r[3]),
            height=int(r[4]),
            caption=str(r[5] or ""),
            taken_at_utc=r[6],
            lat=float(r[7]) if r[7] is not None else None,
            lon=float(r[8]) if r[8] is not None else None,
            matched_lat=float(r[9]) if r[9] is not None else None,
            matched_lon=float(r[10]) if r[10] is not None else None,
            matched_progress=float(r[11]) if r[11] is not None else None,
            match_method=str(r[12] or "unmatched"),
            object_key=str(r[13]) if len(r) > 13 and r[13] else "",
        )
        for r in rows
    ]


def record_audit_event(
    conn: DbConnection,
    *,
    user_id: uuid.UUID,
    event_type: str,
    metadata: dict[str, object],
    project_id: uuid.UUID | None = None,
) -> None:
    params: dict[str, Any] = {
        "user_id": user_id,
        "project_id": project_id,
        "event_type": event_type,
        "metadata_json": json.dumps(metadata),
    }
    try:
        conn.execute(INSERT_AUDIT_EVENT_SQL, params)
        conn.commit()
    except psycopg.errors.ForeignKeyViolation:
        conn.rollback()
        if project_id is not None:
            logger.warning(
                "Project %s no longer exists; recording audit event %s without project_id",
                project_id,
                event_type,
            )
            try:
                conn.execute(INSERT_AUDIT_EVENT_SQL, {**params, "project_id": None})
                conn.commit()
                return
            except psycopg.errors.ForeignKeyViolation:
                conn.rollback()
        logger.warning(
            "Skipping audit event %s due to missing foreign key target",
            event_type,
        )


def default_conn_factory(
    settings: WorkerSettings,
) -> Callable[[], AbstractContextManager[DbConnection]]:

    @contextmanager
    def _connect() -> Iterator[DbConnection]:
        with psycopg.connect(settings.psycopg_dsn) as conn:
            yield conn

    return _connect


def _split_job_into_chunks(
    conn: DbConnection,
    *,
    job: ClaimedJob,
    total_frames: int,
    chunk_size_frames: int,
    preroll_frames: int,
) -> bool:
    marked = conn.execute(
        MARK_JOB_CHUNKED_SQL,
        {
            "job_id": job.id,
            "attempt_count": job.attempt_count,
            "total_frames": total_frames,
        },
    ).fetchone()
    if marked is None:
        conn.commit()
        return False

    chunk_index = 0
    for start in range(0, total_frames, chunk_size_frames):
        end = min(total_frames, start + chunk_size_frames)
        conn.execute(
            INSERT_CHUNK_SQL,
            {
                "id": uuid.uuid4(),
                "render_job_id": job.id,
                "chunk_index": chunk_index,
                "start_frame": start,
                "end_frame": end,
                "preroll_frames": 0 if start == 0 else preroll_frames,
            },
        )
        chunk_index += 1
    conn.commit()
    return True


def _claim_ready_finalize_job(
    conn: DbConnection,
    *,
    lease_seconds: int,
) -> ClaimedJob | None:
    row = conn.execute(CLAIM_READY_FINALIZE_SQL, {"lease_seconds": lease_seconds}).fetchone()
    conn.commit()
    if row is None:
        return None
    return ClaimedJob(
        id=_parse_uuid(row[0]),
        project_id=_parse_uuid(row[1]),
        owner_user_id=_parse_uuid(row[2]),
        spec_json=_parse_spec_json(row[3]),
        attempt_count=int(row[4]),
    )
