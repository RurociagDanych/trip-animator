"""Chunk rendering for claimed render job chunks."""

from __future__ import annotations

import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from pydantic import ValidationError
from trip_object_store import ObjectStore

from trip_worker import runner as _runner
from trip_worker.config import WorkerSettings
from trip_worker.logging_setup import current_rss_mb, elapsed_ms
from trip_worker.manifest import (
    RenderManifest,
    chunk_manifest_key,
)
from trip_worker.render.execute import _execute_render
from trip_worker.render.lease import _ChunkLeaseSession
from trip_worker.render.log import logger
from trip_worker.render.models import (
    ClaimedChunk,
    ClaimedJob,
    DbConnection,
    RenderCallable,
    _parse_spec_json,
    _parse_uuid,
    _sanitize_error_message,
)
from trip_worker.render.sql import (
    CANCEL_REMAINING_CHUNKS_SQL,
    CHUNK_PROGRESS_SUMMARY_SQL,
    CLAIM_SPECIFIC_FINALIZE_SQL,
    FAIL_CHUNKED_JOB_SQL,
    LOAD_JOB_SQL,
    MARK_CHUNK_FAILED_SQL,
    MARK_CHUNK_SUCCEEDED_SQL,
    UPDATE_CHUNKED_PROGRESS_SQL,
)
from trip_worker.render.upload import _delete_blob_best_effort
from trip_worker.renderer import (
    RenderCancelledError,
    WarmPlaywrightHost,
    render_manifest_to_mp4,
)


def process_claimed_chunk(
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    chunk: ClaimedChunk,
    settings: WorkerSettings,
    store: ObjectStore,
    *,
    render_fn: RenderCallable = render_manifest_to_mp4,
    browser_host: WarmPlaywrightHost | None = None,
) -> str:
    started = time.monotonic()
    chunk_extra = {"job_id": chunk.render_job_id, "chunk_id": chunk.id, "stage": "chunk"}
    logger.info(
        "Chunk %d started",
        chunk.chunk_index,
        extra={**chunk_extra, "event": "chunk_start", "rss_mb": current_rss_mb()},
    )
    status = "error"
    try:
        status = _process_claimed_chunk(
            conn_factory,
            chunk,
            settings,
            store,
            render_fn=render_fn,
            browser_host=browser_host,
        )
        return status
    finally:
        logger.info(
            "Chunk %d finished with status %s",
            chunk.chunk_index,
            status,
            extra={
                **chunk_extra,
                "event": "chunk_finish",
                "status": status,
                "duration_ms": elapsed_ms(started),
                "rss_mb": current_rss_mb(),
            },
        )


def _process_claimed_chunk(
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    chunk: ClaimedChunk,
    settings: WorkerSettings,
    store: ObjectStore,
    *,
    render_fn: RenderCallable,
    browser_host: WarmPlaywrightHost | None,
) -> str:
    chunk_started = time.monotonic()
    heartbeat_interval_s = min(
        settings.lease_heartbeat_interval_seconds,
        max(0.05, settings.lease_seconds / 3.0),
    )

    job_meta: ClaimedJob | None = None
    with _ChunkLeaseSession(
        conn_factory,
        chunk=chunk,
        lease_seconds=settings.lease_seconds,
        heartbeat_interval_s=heartbeat_interval_s,
    ) as lease:
        try:

            def _load_inputs(
                conn: DbConnection,
            ) -> tuple[bool, ClaimedJob | None, RenderManifest | None, dict[str, bytes]]:
                row = conn.execute(LOAD_JOB_SQL, {"job_id": chunk.render_job_id}).fetchone()
                if row is None or str(row[5]) != "running":
                    conn.commit()
                    if row is not None and str(row[5]) in {"cancelled", "failed", "succeeded"}:
                        _delete_blob_best_effort(store, chunk_manifest_key(chunk.render_job_id))
                    return (True, None, None, {})
                loaded_job = ClaimedJob(
                    id=_parse_uuid(row[0]),
                    project_id=_parse_uuid(row[1]),
                    owner_user_id=_parse_uuid(row[2]),
                    spec_json=_parse_spec_json(row[3]),
                    attempt_count=int(row[4]),
                )
                cancelled, manifest, photo_assets = (
                    _runner._load_pre_serialized_manifest_and_photo_assets(
                        conn,
                        job_id=loaded_job.id,
                        project_id=loaded_job.project_id,
                        spec_json=loaded_job.spec_json,
                        settings=settings,
                        store=store,
                        load_assets=True,
                    )
                )
                conn.commit()
                return (cancelled, loaded_job, manifest, photo_assets)

            cancelled_at_start, job_meta, manifest, photo_assets = lease.run(_load_inputs)
            if cancelled_at_start or job_meta is None or manifest is None:
                return "cancelled"

            chunk_key = f"outputs/chunks/{chunk.render_job_id}/chunk_{chunk.chunk_index:04d}.mp4"
            lease.start_background_renewer()
            try:
                with tempfile.TemporaryDirectory(prefix="trip_chunk_") as tmpdir:
                    chunk_mp4 = Path(tmpdir) / f"chunk_{chunk.chunk_index:04d}.mp4"
                    _execute_render(
                        render_fn,
                        manifest,
                        chunk_mp4,
                        settings,
                        browser_host=browser_host,
                        on_progress=lease.on_render_progress,
                        is_cancelled=lease.is_cancelled,
                        frame_start=chunk.start_frame,
                        frame_end=chunk.end_frame,
                        preroll_frames=chunk.preroll_frames,
                        photo_assets=photo_assets,
                        gop_aligned=True,
                    )
                    if not lease.renew_lease(force=True):
                        raise RenderCancelledError(
                            f"Chunk {chunk.id} cancelled or lost lease before upload"
                        )
                    upload_started = time.monotonic()
                    store.put_bytes(chunk_key, chunk_mp4.read_bytes(), content_type="video/mp4")
                    logger.info(
                        "Chunk upload finished",
                        extra={
                            "event": "upload_finish",
                            "job_id": chunk.render_job_id,
                            "chunk_id": chunk.id,
                            "stage": "upload",
                            "duration_ms": elapsed_ms(upload_started),
                        },
                    )
            finally:
                lease.stop_background_renewer()

            def _complete_chunk(conn: DbConnection) -> tuple[str, ClaimedJob | None]:
                row = conn.execute(
                    MARK_CHUNK_SUCCEEDED_SQL,
                    {
                        "chunk_id": chunk.id,
                        "attempt_count": chunk.attempt_count,
                        "chunk_object_key": chunk_key,
                    },
                ).fetchone()
                if row is None:
                    conn.commit()
                    if _runner.is_job_cancelled(conn, job_id=chunk.render_job_id):
                        _delete_blob_best_effort(store, chunk_key)
                        return ("cancelled", None)
                    return ("lost_lease", None)

                summary_row = conn.execute(
                    CHUNK_PROGRESS_SUMMARY_SQL, {"job_id": chunk.render_job_id}
                ).fetchone()
                total_c = int(summary_row[0]) if summary_row else 1
                done_c = int(summary_row[1]) if summary_row else 1
                pct = max(1, min(95, round((done_c / max(1, total_c)) * 95)))
                prog_row = conn.execute(
                    UPDATE_CHUNKED_PROGRESS_SQL,
                    {"job_id": chunk.render_job_id, "progress_pct": pct},
                ).fetchone()
                if prog_row is not None:
                    _runner.notify_render_job_event(
                        conn,
                        job_id=chunk.render_job_id,
                        status="running",
                        progress_pct=int(prog_row[1]),
                    )
                conn.commit()

                if done_c >= total_c:
                    fin_row = conn.execute(
                        CLAIM_SPECIFIC_FINALIZE_SQL,
                        {"job_id": chunk.render_job_id, "lease_seconds": settings.lease_seconds},
                    ).fetchone()
                    conn.commit()
                    if fin_row is not None:
                        return (
                            "ready_to_finalize",
                            ClaimedJob(
                                id=_parse_uuid(fin_row[0]),
                                project_id=_parse_uuid(fin_row[1]),
                                owner_user_id=_parse_uuid(fin_row[2]),
                                spec_json=_parse_spec_json(fin_row[3]),
                                attempt_count=int(fin_row[4]),
                            ),
                        )
                return ("succeeded", None)

            status, finalize_job = lease.run(_complete_chunk)
            if status == "ready_to_finalize" and finalize_job is not None:
                return _runner._finalize_chunked_job(conn_factory, finalize_job, settings, store)
            return status

        except RenderCancelledError:
            lease.stop_background_renewer()

            def _handle_chunk_cancel(conn: DbConnection) -> str:
                if not _runner.is_job_cancelled(conn, job_id=chunk.render_job_id):
                    return "lost_lease"
                conn.execute(CANCEL_REMAINING_CHUNKS_SQL, {"job_id": chunk.render_job_id})
                conn.commit()
                _delete_blob_best_effort(store, chunk_manifest_key(chunk.render_job_id))
                return "cancelled"

            return lease.run(_handle_chunk_cancel)

        except Exception as exc:
            lease.stop_background_renewer()
            fatal = isinstance(exc, (ValidationError, ValueError))
            msg = _sanitize_error_message(exc)
            logger.warning(
                "Chunk %s (job %s) failed: %s",
                chunk.id,
                chunk.render_job_id,
                msg,
                extra={
                    "event": "chunk_failed",
                    "job_id": chunk.render_job_id,
                    "chunk_id": chunk.id,
                    "stage": "chunk",
                },
                exc_info=True,
            )

            def _handle_chunk_error(conn: DbConnection) -> tuple[str, uuid.UUID | None]:
                res_row = conn.execute(
                    MARK_CHUNK_FAILED_SQL,
                    {
                        "chunk_id": chunk.id,
                        "attempt_count": chunk.attempt_count,
                        "error_message": msg,
                        "max_attempts": settings.max_attempts,
                        "fatal": fatal,
                    },
                ).fetchone()
                if res_row is None:
                    conn.commit()
                    return ("lost_lease", None)
                chunk_status = str(res_row[0])
                failed_project_id: uuid.UUID | None = None
                if chunk_status == "failed":
                    parent_row = conn.execute(
                        FAIL_CHUNKED_JOB_SQL,
                        {"job_id": chunk.render_job_id, "error_message": msg},
                    ).fetchone()
                    conn.execute(CANCEL_REMAINING_CHUNKS_SQL, {"job_id": chunk.render_job_id})
                    if parent_row is not None:
                        _runner.refund_render_job_credits(
                            conn,
                            job_id=chunk.render_job_id,
                            note="Refund for failed chunked render",
                        )
                        _runner.notify_render_job_event(
                            conn,
                            job_id=chunk.render_job_id,
                            status="failed",
                            progress_pct=int(parent_row[3]) if parent_row[3] is not None else 0,
                        )
                        if len(parent_row) > 2 and parent_row[2] is not None:
                            failed_project_id = _parse_uuid(parent_row[2])
                    conn.commit()
                    _delete_blob_best_effort(store, chunk_manifest_key(chunk.render_job_id))
                    if job_meta is not None:
                        _runner.record_audit_event(
                            conn,
                            user_id=job_meta.owner_user_id,
                            project_id=job_meta.project_id,
                            event_type="render_failed",
                            metadata={
                                "job_id": str(chunk.render_job_id),
                                "chunk_id": str(chunk.id),
                                "error": msg,
                                "fatal": fatal,
                            },
                        )
                else:
                    conn.commit()
                return (chunk_status, failed_project_id)

            chunk_status, failed_project_id = lease.run(_handle_chunk_error)
            if failed_project_id is not None:
                try:
                    lease.run(
                        lambda conn: _runner._record_job_cost_with_metrics_on_conn(
                            conn,
                            job_id=chunk.render_job_id,
                            project_id=failed_project_id,
                            status="failed",
                            fallback_duration_ms=int(round(elapsed_ms(chunk_started))),
                            fallback_chunks=1,
                            settings=settings,
                        )
                    )
                except Exception:
                    logger.warning(
                        "Best-effort local render cost recording failed for %s",
                        chunk.render_job_id,
                        exc_info=True,
                    )
            return chunk_status
