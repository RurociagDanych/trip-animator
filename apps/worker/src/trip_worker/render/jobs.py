"""Whole-job processing for claimed render jobs, including chunk fan-out."""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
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
from trip_worker.render.chunks import process_claimed_chunk
from trip_worker.render.cost import _record_local_render_cost_on_conn
from trip_worker.render.execute import _execute_render
from trip_worker.render.lease import _JobLeaseSession
from trip_worker.render.log import logger
from trip_worker.render.manifests import (
    _compute_spec_total_frames,
    _load_manifest_and_photo_assets,
    _with_film_frame_count,
    probe_film_frame_count,
)
from trip_worker.render.models import (
    ClaimedJob,
    DbConnection,
    FrameCountCallable,
    RenderCallable,
    _sanitize_error_message,
)
from trip_worker.render.queue import _split_job_into_chunks, mark_job_failed
from trip_worker.render.sql import CHECK_STATUS_SQL
from trip_worker.render.upload import _delete_blob_best_effort
from trip_worker.renderer import (
    RenderCancelledError,
    WarmPlaywrightHost,
    render_manifest_to_mp4,
)


def process_claimed_job(
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    job: ClaimedJob,
    settings: WorkerSettings,
    store: ObjectStore,
    *,
    render_fn: RenderCallable = render_manifest_to_mp4,
    browser_host: WarmPlaywrightHost | None = None,
    frame_count_fn: FrameCountCallable = probe_film_frame_count,
) -> str:
    started = time.monotonic()
    job_extra = {"job_id": job.id, "stage": "job"}
    logger.info("Render job started", extra={**job_extra, "event": "job_start"})
    status = "error"
    try:
        status = _process_claimed_job(
            conn_factory,
            job,
            settings,
            store,
            render_fn=render_fn,
            browser_host=browser_host,
            frame_count_fn=frame_count_fn,
        )
        return status
    finally:
        total_ms = elapsed_ms(started)
        if status != "chunked_in_progress":
            _runner.record_render_outcome(job.id, status)
        logger.info(
            "Render job finished with status %s",
            status,
            extra={
                **job_extra,
                "event": "job_finish",
                "status": status,
                "duration_ms": total_ms,
                "rss_mb": current_rss_mb(),
            },
        )


def _process_claimed_job(
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    job: ClaimedJob,
    settings: WorkerSettings,
    store: ObjectStore,
    *,
    render_fn: RenderCallable,
    browser_host: WarmPlaywrightHost | None,
    frame_count_fn: FrameCountCallable,
) -> str:
    started_at = datetime.now(UTC)
    started_mono = time.monotonic()
    heartbeat_interval_s = min(
        settings.lease_heartbeat_interval_seconds,
        max(0.05, settings.lease_seconds / 3.0),
    )

    with _JobLeaseSession(
        conn_factory,
        job=job,
        lease_seconds=settings.lease_seconds,
        heartbeat_interval_s=heartbeat_interval_s,
    ) as lease:
        result_status = _run_claimed_job_in_lease(
            lease,
            conn_factory=conn_factory,
            job=job,
            settings=settings,
            store=store,
            started_at=started_at,
            render_fn=render_fn,
            browser_host=browser_host,
            frame_count_fn=frame_count_fn,
        )
        if result_status in {"succeeded", "failed", "cancelled"}:
            duration_ms = int(round(elapsed_ms(started_mono)))
            try:
                lease.run(
                    lambda conn: _record_local_render_cost_on_conn(
                        conn,
                        job_id=job.id,
                        project_id=job.project_id,
                        status=result_status,
                        duration_ms=duration_ms,
                        settings=settings,
                    )
                )
            except Exception:
                logger.warning(
                    "Best-effort local render cost recording failed for %s",
                    job.id,
                    exc_info=True,
                )
        return result_status


def _run_claimed_job_in_lease(
    lease: _JobLeaseSession,
    *,
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    job: ClaimedJob,
    settings: WorkerSettings,
    store: ObjectStore,
    started_at: datetime,
    render_fn: RenderCallable,
    browser_host: WarmPlaywrightHost | None,
    frame_count_fn: FrameCountCallable,
) -> str:
    try:
        total_frames_spec = _compute_spec_total_frames(job.spec_json)
        cinematic_stops = job.spec_json.get("photo_card_style") == "cinematic_stop"
        if cinematic_stops:

            def _load_probe_manifest(
                conn: DbConnection,
            ) -> tuple[bool, RenderManifest | None, dict[str, bytes]]:
                return _load_manifest_and_photo_assets(
                    conn,
                    job_id=job.id,
                    project_id=job.project_id,
                    spec_json=job.spec_json,
                    settings=settings,
                    store=store,
                    load_assets=False,
                )

            probe_cancelled, probe_manifest, _ = lease.run(_load_probe_manifest)
            if probe_cancelled or probe_manifest is None:
                return "cancelled"
            if probe_manifest.photos:
                probe_started = time.monotonic()
                logger.info(
                    "Probe started",
                    extra={"event": "probe_start", "job_id": job.id, "stage": "probe"},
                )
                total_frames_spec = frame_count_fn(probe_manifest, settings, browser_host)
                logger.info(
                    "Probe finished: %d frames",
                    total_frames_spec,
                    extra={
                        "event": "probe_finish",
                        "job_id": job.id,
                        "stage": "probe",
                        "duration_ms": elapsed_ms(probe_started),
                    },
                )

        if total_frames_spec > settings.chunk_threshold_frames:

            def _prepare_chunked(
                conn: DbConnection,
            ) -> tuple[bool, bool]:
                if _runner.is_job_cancelled(conn, job_id=job.id):
                    return (True, False)
                _cancelled, _manifest, _assets = _load_manifest_and_photo_assets(
                    conn,
                    job_id=job.id,
                    project_id=job.project_id,
                    spec_json=job.spec_json,
                    settings=settings,
                    store=store,
                    load_assets=False,
                )
                if _cancelled or _manifest is None:
                    return (True, False)
                if cinematic_stops:
                    _manifest = _with_film_frame_count(_manifest, total_frames_spec)
                manifest_key = chunk_manifest_key(job.id)
                store.put_bytes(
                    manifest_key,
                    _manifest.model_dump_json().encode("utf-8"),
                    content_type="application/json",
                )
                split_ok = _split_job_into_chunks(
                    conn,
                    job=job,
                    total_frames=total_frames_spec,
                    chunk_size_frames=settings.chunk_size_frames,
                    preroll_frames=settings.chunk_preroll_frames,
                )
                if not split_ok:
                    _delete_blob_best_effort(store, manifest_key)
                return (False, split_ok)

            cancelled_at_start, split_ok = lease.run(_prepare_chunked)
            if cancelled_at_start:
                return "cancelled"
            if not split_ok:
                return "lost_lease"

            while True:
                with conn_factory() as chunk_conn:
                    next_chunk = _runner.claim_next_chunk(
                        chunk_conn,
                        max_attempts=settings.max_attempts,
                        lease_seconds=settings.lease_seconds,
                        job_id=job.id,
                    )
                if next_chunk is None:
                    with conn_factory() as check_conn:
                        row = check_conn.execute(CHECK_STATUS_SQL, {"job_id": job.id}).fetchone()
                        check_conn.commit()
                    if row is not None and str(row[0]) in {"succeeded", "failed", "cancelled"}:
                        return str(row[0])
                    return "chunked_in_progress"
                chunk_result = process_claimed_chunk(
                    conn_factory,
                    next_chunk,
                    settings,
                    store,
                    render_fn=render_fn,
                    browser_host=browser_host,
                )
                if chunk_result in {"succeeded", "failed", "cancelled"}:
                    with conn_factory() as check_conn:
                        row = check_conn.execute(CHECK_STATUS_SQL, {"job_id": job.id}).fetchone()
                        check_conn.commit()
                    if row is not None and str(row[0]) in {"succeeded", "failed", "cancelled"}:
                        return str(row[0])

        def _load_job_inputs(
            conn: DbConnection,
        ) -> tuple[bool, RenderManifest | None, dict[str, bytes]]:
            return _load_manifest_and_photo_assets(
                conn,
                job_id=job.id,
                project_id=job.project_id,
                spec_json=job.spec_json,
                settings=settings,
                store=store,
            )

        cancelled_at_start, manifest, photo_assets = lease.run(_load_job_inputs)
        if cancelled_at_start or manifest is None:
            return "cancelled"
        if cinematic_stops:
            manifest = _with_film_frame_count(manifest, total_frames_spec)

        output_key = f"outputs/{job.id}.mp4"
        thumbnail_key = f"outputs/{job.id}.webp"

        lease.start_background_renewer()
        try:
            with tempfile.TemporaryDirectory(prefix="trip_render_") as tmpdir:
                tmp_root = Path(tmpdir)
                mp4_path = tmp_root / f"{job.id}.mp4"

                _execute_render(
                    render_fn,
                    manifest,
                    mp4_path,
                    settings,
                    browser_host=browser_host,
                    on_progress=lease.on_render_progress,
                    is_cancelled=lease.is_cancelled,
                    photo_assets=photo_assets,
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

        def _complete_job(conn: DbConnection) -> str:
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
                    return "cancelled"
                logger.warning(
                    "Lost lease/fencing token for job %s (attempt=%d) before commit",
                    job.id,
                    job.attempt_count,
                    extra={"event": "lease_lost", "job_id": job.id, "stage": "commit"},
                )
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
                    "render_started_at": started_at.isoformat(),
                    "render_completed_at": completed_at.isoformat(),
                },
            )
            return "succeeded"

        return lease.run(_complete_job)

    except RenderCancelledError:
        lease.stop_background_renewer()

        def _handle_cancel(conn: DbConnection) -> str:
            if not _runner.is_job_cancelled(conn, job_id=job.id):
                logger.warning(
                    "Lost lease/fencing token for job %s (attempt=%d); aborting cleanly",
                    job.id,
                    job.attempt_count,
                    extra={"event": "lease_lost", "job_id": job.id, "stage": "cancel"},
                )
                return "lost_lease"
            logger.info(
                "Render job %s cancelled; aborting cleanly",
                job.id,
                extra={"event": "job_cancelled", "job_id": job.id, "stage": "cancel"},
            )
            _runner.record_audit_event(
                conn,
                user_id=job.owner_user_id,
                project_id=job.project_id,
                event_type="render_cancelled",
                metadata={"job_id": str(job.id), "project_id": str(job.project_id)},
            )
            return "cancelled"

        return lease.run(_handle_cancel)

    except (ValidationError, ValueError) as exc:
        lease.stop_background_renewer()
        msg = _sanitize_error_message(exc)
        logger.warning(
            "Render job %s failed validation fatally: %s",
            job.id,
            msg,
            extra={"event": "job_failed_fatal", "job_id": job.id, "stage": "job"},
        )

        def _handle_fatal(conn: DbConnection) -> str:
            final_status = mark_job_failed(
                conn,
                job_id=job.id,
                attempt_count=job.attempt_count,
                error_message=msg,
                max_attempts=settings.max_attempts,
                fatal=True,
            )
            if final_status is None:
                logger.warning(
                    "Fencing token lost for job %s (attempt=%d) during fatal failure",
                    job.id,
                    job.attempt_count,
                    extra={"event": "lease_lost", "job_id": job.id, "stage": "fail"},
                )
                return "lost_lease"
            _runner.record_audit_event(
                conn,
                user_id=job.owner_user_id,
                project_id=job.project_id,
                event_type="render_failed",
                metadata={"job_id": str(job.id), "error": msg, "fatal": True},
            )
            return final_status

        return lease.run(_handle_fatal)

    except Exception as exc:
        lease.stop_background_renewer()
        msg = _sanitize_error_message(exc)
        logger.exception(
            "Render job %s failed: %s",
            job.id,
            msg,
            extra={"event": "job_failed", "job_id": job.id, "stage": "job"},
        )

        def _handle_error(conn: DbConnection) -> str:
            final_status = mark_job_failed(
                conn,
                job_id=job.id,
                attempt_count=job.attempt_count,
                error_message=msg,
                max_attempts=settings.max_attempts,
                fatal=False,
            )
            if final_status is None:
                logger.warning(
                    "Fencing token lost for job %s (attempt=%d) during error handling",
                    job.id,
                    job.attempt_count,
                    extra={"event": "lease_lost", "job_id": job.id, "stage": "fail"},
                )
                return "lost_lease"
            _runner.record_audit_event(
                conn,
                user_id=job.owner_user_id,
                project_id=job.project_id,
                event_type="render_failed",
                metadata={
                    "job_id": str(job.id),
                    "attempt": job.attempt_count,
                    "status_after": final_status,
                    "error": msg,
                },
            )
            return final_status

        return lease.run(_handle_error)
