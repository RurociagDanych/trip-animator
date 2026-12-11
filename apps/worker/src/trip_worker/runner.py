"""Render worker entrypoint: run loop and re-exports of the render package API."""

from __future__ import annotations

import inspect
import logging
import signal
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from trip_object_store import ObjectStore, build_object_store
from trip_telemetry import summit_names_loader
from trip_telemetry.operational_events import (
    record_cost_event,
    record_render_outcome,
    start_service_heartbeat,
)

from trip_worker.config import WorkerSettings
from trip_worker.encoder import (
    concat_mp4_chunks,
    extract_thumbnail,
    verify_mp4_output,
)
from trip_worker.logging_setup import configure_logging
from trip_worker.manifest import build_render_manifest
from trip_worker.render.chunks import (
    _process_claimed_chunk,
    process_claimed_chunk,
)
from trip_worker.render.cost import (
    _record_job_cost_with_metrics_on_conn,
    _record_local_render_cost_best_effort,
    _record_local_render_cost_on_conn,
)
from trip_worker.render.execute import (
    _execute_render,
    _invoke_render_fn,
    _render_fn_accepts_browser,
)
from trip_worker.render.jobs import (
    _process_claimed_job,
    _run_claimed_job_in_lease,
    process_claimed_job,
)
from trip_worker.render.lease import (
    _ChunkLeaseSession,
    _JobLeaseSession,
)
from trip_worker.render.manifests import (
    _compute_spec_total_frames,
    _load_manifest_and_photo_assets,
    _load_pre_serialized_manifest_and_photo_assets,
    _with_film_frame_count,
    probe_film_frame_count,
)
from trip_worker.render.models import (
    ClaimedChunk,
    ClaimedJob,
    DbConnection,
    DbCursor,
    FrameCountCallable,
    RenderCallable,
    _parse_spec_json,
    _parse_uuid,
    _sanitize_error_message,
)
from trip_worker.render.queue import (
    _claim_ready_finalize_job,
    _split_job_into_chunks,
    claim_next_chunk,
    claim_next_job,
    default_conn_factory,
    is_job_cancelled,
    load_project_photos,
    load_project_stages,
    load_project_title,
    mark_job_failed,
    mark_job_succeeded,
    notify_render_job_event,
    reap_exhausted_chunks,
    reap_exhausted_jobs,
    record_audit_event,
    refund_render_job_credits,
    update_chunk_progress,
    update_job_progress,
)
from trip_worker.render.sql import (
    CANCEL_REMAINING_CHUNKS_SQL,
    CHECK_STATUS_SQL,
    CHUNK_HEARTBEAT_SQL,
    CHUNK_PROGRESS_SUMMARY_SQL,
    CLAIM_CHUNK_FOR_JOB_SQL,
    CLAIM_CHUNK_SQL,
    CLAIM_JOB_SQL,
    CLAIM_READY_FINALIZE_SQL,
    CLAIM_SPECIFIC_FINALIZE_SQL,
    FAIL_CHUNKED_JOB_SQL,
    HEARTBEAT_SQL,
    INSERT_AUDIT_EVENT_SQL,
    INSERT_CHUNK_SQL,
    JOB_COST_METRICS_SQL,
    LOAD_JOB_SQL,
    LOAD_PROJECT_PHOTOS_SQL,
    LOAD_PROJECT_SQL,
    LOAD_STAGES_SQL,
    LOAD_SUCCEEDED_CHUNKS_SQL,
    MARK_CHUNK_FAILED_SQL,
    MARK_CHUNK_SUCCEEDED_SQL,
    MARK_FAILED_SQL,
    MARK_JOB_CHUNKED_SQL,
    MARK_SUCCEEDED_SQL,
    NOTIFY_RENDER_JOB_SQL,
    REAP_EXHAUSTED_CHUNKS_SQL,
    REAP_EXHAUSTED_SQL,
    REFUND_JOB_CREDITS_SQL,
    UPDATE_CHUNKED_PROGRESS_SQL,
)
from trip_worker.render.upload import (
    _cleanup_chunk_blobs_after_success,
    _delete_blob_best_effort,
    _finalize_chunked_job,
    _verify_and_upload_render,
)
from trip_worker.renderer import (
    WarmPlaywrightHost,
    render_manifest_to_mp4,
)

__all__ = [
    "CANCEL_REMAINING_CHUNKS_SQL",
    "CHECK_STATUS_SQL",
    "CHUNK_HEARTBEAT_SQL",
    "CHUNK_PROGRESS_SUMMARY_SQL",
    "CLAIM_CHUNK_FOR_JOB_SQL",
    "CLAIM_CHUNK_SQL",
    "CLAIM_JOB_SQL",
    "CLAIM_READY_FINALIZE_SQL",
    "CLAIM_SPECIFIC_FINALIZE_SQL",
    "ClaimedChunk",
    "ClaimedJob",
    "DbConnection",
    "DbCursor",
    "FAIL_CHUNKED_JOB_SQL",
    "FrameCountCallable",
    "HEARTBEAT_SQL",
    "INSERT_AUDIT_EVENT_SQL",
    "INSERT_CHUNK_SQL",
    "JOB_COST_METRICS_SQL",
    "LOAD_JOB_SQL",
    "LOAD_PROJECT_PHOTOS_SQL",
    "LOAD_PROJECT_SQL",
    "LOAD_STAGES_SQL",
    "LOAD_SUCCEEDED_CHUNKS_SQL",
    "MARK_CHUNK_FAILED_SQL",
    "MARK_CHUNK_SUCCEEDED_SQL",
    "MARK_FAILED_SQL",
    "MARK_JOB_CHUNKED_SQL",
    "MARK_SUCCEEDED_SQL",
    "NOTIFY_RENDER_JOB_SQL",
    "REAP_EXHAUSTED_CHUNKS_SQL",
    "REAP_EXHAUSTED_SQL",
    "REFUND_JOB_CREDITS_SQL",
    "RenderCallable",
    "UPDATE_CHUNKED_PROGRESS_SQL",
    "_ChunkLeaseSession",
    "_JobLeaseSession",
    "_claim_ready_finalize_job",
    "_cleanup_chunk_blobs_after_success",
    "_compute_spec_total_frames",
    "_delete_blob_best_effort",
    "_execute_render",
    "_finalize_chunked_job",
    "_invoke_render_fn",
    "_load_manifest_and_photo_assets",
    "_load_pre_serialized_manifest_and_photo_assets",
    "_parse_spec_json",
    "_parse_uuid",
    "_process_claimed_chunk",
    "_process_claimed_job",
    "_record_job_cost_with_metrics_on_conn",
    "_record_local_render_cost_best_effort",
    "_record_local_render_cost_on_conn",
    "_render_fn_accepts_browser",
    "_run_claimed_job_in_lease",
    "_sanitize_error_message",
    "_split_job_into_chunks",
    "_verify_and_upload_render",
    "_with_film_frame_count",
    "build_render_manifest",
    "claim_next_chunk",
    "claim_next_job",
    "concat_mp4_chunks",
    "default_conn_factory",
    "extract_thumbnail",
    "is_job_cancelled",
    "load_project_photos",
    "load_project_stages",
    "load_project_title",
    "mark_job_failed",
    "mark_job_succeeded",
    "notify_render_job_event",
    "probe_film_frame_count",
    "process_claimed_chunk",
    "process_claimed_job",
    "reap_exhausted_chunks",
    "reap_exhausted_jobs",
    "record_audit_event",
    "record_cost_event",
    "record_render_outcome",
    "refund_render_job_credits",
    "run_once",
    "run_worker_loop",
    "summit_names_loader",
    "update_chunk_progress",
    "update_job_progress",
    "verify_mp4_output",
]

logger = logging.getLogger(__name__)


def run_once(
    settings: WorkerSettings | None = None,
    *,
    conn_factory: Callable[[], AbstractContextManager[DbConnection]] | None = None,
    store: ObjectStore | None = None,
    render_fn: RenderCallable = render_manifest_to_mp4,
    browser_host: WarmPlaywrightHost | None = None,
    frame_count_fn: FrameCountCallable = probe_film_frame_count,
    on_requeued: Callable[[], None] | None = None,
) -> bool:
    cfg = settings or WorkerSettings()
    cf = conn_factory or default_conn_factory(cfg)
    obj_store = store or build_object_store(cfg.object_store_config())

    with cf() as conn:
        reap_exhausted_jobs(conn, max_attempts=cfg.max_attempts, settings=cfg)
        reap_exhausted_chunks(conn, max_attempts=cfg.max_attempts, settings=cfg)

        chunk = claim_next_chunk(
            conn,
            max_attempts=cfg.max_attempts,
            lease_seconds=cfg.lease_seconds,
        )
        if chunk is None:
            finalize_job = _claim_ready_finalize_job(conn, lease_seconds=cfg.lease_seconds)
        else:
            finalize_job = None

        if chunk is None and finalize_job is None:
            job = claim_next_job(
                conn,
                max_attempts=cfg.max_attempts,
                lease_seconds=cfg.lease_seconds,
            )
        else:
            job = None

    if chunk is not None:
        chunk_status = process_claimed_chunk(
            cf,
            chunk,
            cfg,
            obj_store,
            render_fn=render_fn,
            browser_host=browser_host,
        )
        if chunk_status == "queued" and on_requeued is not None:
            on_requeued()
        return True

    if finalize_job is not None:
        final_status = _finalize_chunked_job(cf, finalize_job, cfg, obj_store)
        record_render_outcome(finalize_job.id, final_status)
        return True

    if job is None:
        return False

    job_status = process_claimed_job(
        cf,
        job,
        cfg,
        obj_store,
        render_fn=render_fn,
        browser_host=browser_host,
        frame_count_fn=frame_count_fn,
    )
    if job_status == "queued" and on_requeued is not None:
        on_requeued()
    return True


def _worker_thread_loop(
    cfg: WorkerSettings,
    stop_event: threading.Event,
    worker_idx: int,
) -> None:
    logger.debug("Worker thread %d started", worker_idx)
    run_once_params = inspect.signature(run_once).parameters
    accepts_browser_host = "browser_host" in run_once_params
    accepts_on_requeued = "on_requeued" in run_once_params
    with WarmPlaywrightHost(cfg) as browser_host:
        while not stop_event.is_set():
            requeued = False

            def _mark_requeued() -> None:
                nonlocal requeued
                requeued = True

            try:
                kwargs: dict[str, Any] = {}
                if accepts_browser_host:
                    kwargs["browser_host"] = browser_host
                if accepts_on_requeued:
                    kwargs["on_requeued"] = _mark_requeued
                did_work = run_once(cfg, **kwargs)
            except Exception:
                logger.exception("Worker loop iteration failed (worker=%d)", worker_idx)
                did_work = False

            if requeued and not stop_event.is_set():
                if cfg.retry_backoff_seconds > 0:
                    stop_event.wait(timeout=cfg.retry_backoff_seconds)
            elif not did_work and not stop_event.is_set():
                stop_event.wait(timeout=cfg.poll_interval_seconds)


def run_worker_loop(settings: WorkerSettings | None = None, *, once: bool = False) -> None:
    configure_logging()
    cfg = settings or WorkerSettings()
    logger.info(
        "Worker initialized (render_base_url=%s, concurrency=%d, once=%s)",
        cfg.render_base_url,
        cfg.worker_concurrency,
        once,
    )
    if once:
        run_once(cfg)
        return

    stop_event = threading.Event()
    heartbeat_stop = start_service_heartbeat("worker", stop_event=stop_event)

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        if cfg.worker_concurrency <= 1:
            _worker_thread_loop(cfg, stop_event, 0)
            return

        threads = [
            threading.Thread(
                target=_worker_thread_loop,
                args=(cfg, stop_event, idx),
                name=f"trip-worker-{idx}",
                daemon=False,
            )
            for idx in range(cfg.worker_concurrency)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        heartbeat_stop.set()
