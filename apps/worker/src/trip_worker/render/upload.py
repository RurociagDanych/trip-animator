"""Encode verification, upload and chunk concatenation for finished renders."""

from __future__ import annotations

import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from trip_object_store import ObjectStore

from trip_worker import runner as _runner
from trip_worker.config import WorkerSettings
from trip_worker.encoder import (
    ProbeResult,
)
from trip_worker.logging_setup import elapsed_ms
from trip_worker.manifest import (
    RenderManifest,
    chunk_manifest_key,
)
from trip_worker.render.lease import _JobLeaseSession
from trip_worker.render.log import logger
from trip_worker.render.models import ClaimedJob, DbConnection, _sanitize_error_message
from trip_worker.render.sql import (
    CANCEL_REMAINING_CHUNKS_SQL,
    FAIL_CHUNKED_JOB_SQL,
    LOAD_SUCCEEDED_CHUNKS_SQL,
)
from trip_worker.renderer import (
    RenderCancelledError,
)


def _delete_blob_best_effort(store: ObjectStore, key: str) -> None:
    try:
        store.delete(key)
    except Exception:
        logger.debug("Best-effort blob delete failed for %s", key, exc_info=True)


def _cleanup_chunk_blobs_after_success(
    store: ObjectStore, job_id: uuid.UUID, chunk_keys: Sequence[str]
) -> None:
    """Delete the chunk manifest and chunk blobs of a job already committed as succeeded.

    Runs outside the DB transaction and swallows every error: the render is
    already finished, so a leftover blob must never turn the job into a failure.
    """
    for key in (chunk_manifest_key(job_id), *chunk_keys):
        try:
            store.delete(key)
        except Exception:
            logger.warning(
                "Post-success cleanup of %s failed for job %s", key, job_id, exc_info=True
            )


def _verify_and_upload_render(
    mp4_path: Path,
    manifest: RenderManifest,
    settings: WorkerSettings,
    lease: _JobLeaseSession,
    store: ObjectStore,
    *,
    job_id: uuid.UUID,
    output_key: str,
    thumbnail_key: str,
) -> ProbeResult:
    if not lease.update_progress(97, force=True):
        raise RenderCancelledError(f"Render job {job_id} cancelled or fenced before ffprobe")

    probe = _runner.verify_mp4_output(
        mp4_path,
        expected_width=manifest.width,
        expected_height=manifest.height,
        expected_duration_s=manifest.duration_s,
        duration_tolerance_s=max(1.5, manifest.duration_s * 0.25),
        timeout_seconds=settings.ffprobe_timeout_seconds,
    )
    thumb_path = mp4_path.with_suffix(".webp")
    _runner.extract_thumbnail(
        mp4_path,
        thumb_path,
        seek_seconds=min(0.5, manifest.duration_s * 0.25),
        width=min(640, manifest.width),
        timeout_seconds=settings.ffmpeg_timeout_seconds,
    )
    if not lease.update_progress(99, force=True):
        raise RenderCancelledError(f"Render job {job_id} cancelled or fenced before upload")

    upload_started = time.monotonic()
    store.put_file(output_key, mp4_path, content_type="video/mp4")
    store.put_bytes(thumbnail_key, thumb_path.read_bytes(), content_type="image/webp")
    logger.info(
        "Render upload finished",
        extra={
            "event": "upload_finish",
            "job_id": job_id,
            "stage": "upload",
            "duration_ms": elapsed_ms(upload_started),
        },
    )
    return probe


def _finalize_chunked_job(
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    job: ClaimedJob,
    settings: WorkerSettings,
    store: ObjectStore,
    *,
    started_at: datetime | None = None,
) -> str:
    t_start = started_at or datetime.now(UTC)
    finalize_started = time.monotonic()
    chunks_count = 1
    heartbeat_interval_s = min(
        settings.lease_heartbeat_interval_seconds,
        max(0.05, settings.lease_seconds / 3.0),
    )

    def _record_final_cost(
        lease: _JobLeaseSession,
        *,
        status: str,
        fallback_chunks: int,
    ) -> None:
        try:
            lease.run(
                lambda conn: _runner._record_job_cost_with_metrics_on_conn(
                    conn,
                    job_id=job.id,
                    project_id=job.project_id,
                    status=status,
                    fallback_duration_ms=int(round(elapsed_ms(finalize_started))),
                    fallback_chunks=fallback_chunks,
                    settings=settings,
                )
            )
        except Exception:
            logger.warning(
                "Best-effort local render cost recording failed for %s",
                job.id,
                exc_info=True,
            )

    with _JobLeaseSession(
        conn_factory,
        job=job,
        lease_seconds=settings.lease_seconds,
        heartbeat_interval_s=heartbeat_interval_s,
    ) as lease:
        try:

            def _load_for_finalize(
                conn: DbConnection,
            ) -> tuple[bool, RenderManifest | None, list[tuple[int, int, int, str]]]:
                cancelled, manifest, _ = _runner._load_pre_serialized_manifest_and_photo_assets(
                    conn,
                    job_id=job.id,
                    project_id=job.project_id,
                    spec_json=job.spec_json,
                    settings=settings,
                    store=store,
                    load_assets=False,
                )
                if cancelled or manifest is None:
                    return (True, None, [])
                chunk_rows = conn.execute(LOAD_SUCCEEDED_CHUNKS_SQL, {"job_id": job.id}).fetchall()
                conn.commit()
                chunks_meta = [
                    (int(r[0]), int(r[1]), int(r[2]), str(r[3]))
                    for r in chunk_rows
                    if r[3] is not None
                ]
                return (False, manifest, chunks_meta)

            cancelled, manifest, chunks_meta = lease.run(_load_for_finalize)
            if cancelled or manifest is None:
                if cancelled:
                    _delete_blob_best_effort(store, chunk_manifest_key(job.id))
                    _record_final_cost(lease, status="cancelled", fallback_chunks=chunks_count)
                return "cancelled"
            if not chunks_meta:
                raise ValueError("No succeeded chunks available for finalization")
            chunks_count = len(chunks_meta)

            output_key = f"outputs/{job.id}.mp4"
            thumbnail_key = f"outputs/{job.id}.webp"

            lease.start_background_renewer()
            try:
                with tempfile.TemporaryDirectory(prefix="trip_concat_") as tmpdir:
                    tmp_root = Path(tmpdir)
                    chunk_paths: list[Path] = []
                    for c_idx, _sf, _ef, obj_key in chunks_meta:
                        c_path = tmp_root / f"chunk_{c_idx:04d}.mp4"
                        c_path.write_bytes(store.get_bytes(obj_key))
                        chunk_paths.append(c_path)

                    mp4_path = tmp_root / f"{job.id}.mp4"

                    _runner.concat_mp4_chunks(
                        chunk_paths,
                        mp4_path,
                        timeout_seconds=settings.ffmpeg_timeout_seconds,
                    )

                    probe = _runner._verify_and_upload_render(
                        mp4_path,
                        manifest,
                        settings,
                        lease,
                        store,
                        job_id=job.id,
                        output_key=output_key,
                        thumbnail_key=thumbnail_key,
                    )
            finally:
                lease.stop_background_renewer()

            completed_at = datetime.now(UTC)
            expires_at = completed_at + timedelta(hours=settings.output_ttl_hours)

            def _commit_final(conn: DbConnection) -> str:
                committed = _runner.mark_job_succeeded(
                    conn,
                    job_id=job.id,
                    attempt_count=job.attempt_count,
                    output_object_key=output_key,
                    thumbnail_key=thumbnail_key,
                    expires_at=expires_at,
                )
                if not committed:
                    if _runner.is_job_cancelled(conn, job_id=job.id):
                        _delete_blob_best_effort(store, output_key)
                        _delete_blob_best_effort(store, thumbnail_key)
                        _delete_blob_best_effort(store, chunk_manifest_key(job.id))
                        return "cancelled"
                    return "lost_lease"

                _runner.record_audit_event(
                    conn,
                    user_id=job.owner_user_id,
                    project_id=job.project_id,
                    event_type="render_succeeded",
                    metadata={
                        "job_id": str(job.id),
                        "project_id": str(job.project_id),
                        "width": probe.width,
                        "height": probe.height,
                        "duration_s": probe.duration_s,
                        "fps": manifest.fps,
                        "is_preview": manifest.is_preview,
                        "is_chunked": True,
                        "chunk_count": len(chunks_meta),
                        "render_started_at": t_start.isoformat(),
                        "render_completed_at": completed_at.isoformat(),
                    },
                )
                return "succeeded"

            final_status = lease.run(_commit_final)
            if final_status == "succeeded":
                _cleanup_chunk_blobs_after_success(store, job.id, [m[3] for m in chunks_meta])
            if final_status in {"succeeded", "cancelled"}:
                _record_final_cost(lease, status=final_status, fallback_chunks=chunks_count)
            return final_status

        except RenderCancelledError:
            lease.stop_background_renewer()

            def _cancel_cleanup(conn: DbConnection) -> str:
                if not _runner.is_job_cancelled(conn, job_id=job.id):
                    return "lost_lease"
                conn.execute(CANCEL_REMAINING_CHUNKS_SQL, {"job_id": job.id})
                conn.commit()
                _delete_blob_best_effort(store, chunk_manifest_key(job.id))
                _runner.record_audit_event(
                    conn,
                    user_id=job.owner_user_id,
                    project_id=job.project_id,
                    event_type="render_cancelled",
                    metadata={"job_id": str(job.id), "project_id": str(job.project_id)},
                )
                return "cancelled"

            cancel_status = lease.run(_cancel_cleanup)
            if cancel_status == "cancelled":
                _record_final_cost(lease, status="cancelled", fallback_chunks=chunks_count)
            return cancel_status

        except Exception as exc:
            lease.stop_background_renewer()
            msg = _sanitize_error_message(exc)
            logger.exception("Chunked job %s finalization failed: %s", job.id, msg)

            def _fail_final(conn: DbConnection) -> tuple[str, bool]:
                row = conn.execute(
                    FAIL_CHUNKED_JOB_SQL, {"job_id": job.id, "error_message": msg}
                ).fetchone()
                conn.execute(CANCEL_REMAINING_CHUNKS_SQL, {"job_id": job.id})
                if row is not None:
                    _runner.refund_render_job_credits(
                        conn, job_id=job.id, note="Refund for failed chunked render"
                    )
                    _runner.notify_render_job_event(
                        conn,
                        job_id=job.id,
                        status="failed",
                        progress_pct=int(row[3]) if row[3] is not None else 0,
                    )
                conn.commit()
                _delete_blob_best_effort(store, chunk_manifest_key(job.id))
                if row is None and _runner.is_job_cancelled(conn, job_id=job.id):
                    # Cancelled or deleted mid-finalize: no failure to audit or refund.
                    return ("cancelled", False)
                _runner.record_audit_event(
                    conn,
                    user_id=job.owner_user_id,
                    project_id=job.project_id,
                    event_type="render_failed",
                    metadata={"job_id": str(job.id), "error": msg, "is_chunked": True},
                )
                return ("failed", row is not None)

            fail_status, transitioned = lease.run(_fail_final)
            if transitioned:
                _record_final_cost(lease, status="failed", fallback_chunks=chunks_count)
            return fail_status
