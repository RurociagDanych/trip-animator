"""Heartbeat and cancellation lease sessions for claimed jobs and chunks."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack

import psycopg

from trip_worker import runner as _runner
from trip_worker.render.log import logger
from trip_worker.render.models import ClaimedChunk, ClaimedJob, DbConnection
from trip_worker.render.queue import update_chunk_progress, update_job_progress


class _JobLeaseSession:
    def __init__(
        self,
        conn_factory: Callable[[], AbstractContextManager[DbConnection]],
        *,
        job: ClaimedJob,
        lease_seconds: int,
        heartbeat_interval_s: float,
    ) -> None:
        self._conn_factory = conn_factory
        self._job = job
        self._lease_seconds = lease_seconds
        self._heartbeat_interval_s = heartbeat_interval_s
        self._lock = threading.Lock()
        self._stack = ExitStack()
        self._conn: DbConnection | None = None
        self._progress_pct = 0
        self._last_db_heartbeat_at: float | None = None
        self._last_cancel_check_at: float | None = None
        self._lease_lost = False
        self._stop_event = threading.Event()
        self._renew_thread: threading.Thread | None = None

    def __enter__(self) -> _JobLeaseSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop_background_renewer()
        with self._lock:
            self._conn = None
            self._stack.close()

    def _get_conn_locked(self) -> DbConnection:
        if self._conn is None:
            self._conn = self._stack.enter_context(self._conn_factory())
        return self._conn

    def _reset_conn_locked(self) -> None:
        self._conn = None
        self._stack.close()
        self._stack = ExitStack()

    def run[T](self, fn: Callable[[DbConnection], T]) -> T:
        with self._lock:
            try:
                return fn(self._get_conn_locked())
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._reset_conn_locked()
                return fn(self._get_conn_locked())

    def update_progress(self, progress_pct: int, *, force: bool = False) -> bool:
        clamped = max(0, min(99, progress_pct))
        with self._lock:
            self._progress_pct = max(self._progress_pct, clamped)
            if self._lease_lost:
                return False
            now = time.monotonic()
            if (
                not force
                and self._last_db_heartbeat_at is not None
                and (now - self._last_db_heartbeat_at) < self._heartbeat_interval_s
            ):
                return True

            def _do_update(conn: DbConnection) -> bool:
                return update_job_progress(
                    conn,
                    job_id=self._job.id,
                    attempt_count=self._job.attempt_count,
                    progress_pct=self._progress_pct,
                    lease_seconds=self._lease_seconds,
                )

            try:
                ok = _do_update(self._get_conn_locked())
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._reset_conn_locked()
                ok = _do_update(self._get_conn_locked())

            done_at = time.monotonic()
            self._last_db_heartbeat_at = done_at
            self._last_cancel_check_at = done_at
            if not ok:
                self._lease_lost = True
            return ok

    def on_render_progress(self, completed_frames: int, total_frames: int) -> bool:
        pct = max(1, min(95, round((completed_frames / max(1, total_frames)) * 95)))
        return self.update_progress(pct, force=completed_frames >= total_frames)

    def is_cancelled(self) -> bool:
        with self._lock:
            if self._lease_lost:
                return True
            now = time.monotonic()
            if (
                self._last_cancel_check_at is not None
                and (now - self._last_cancel_check_at) < self._heartbeat_interval_s
            ):
                return False

            try:
                cancelled = _runner.is_job_cancelled(self._get_conn_locked(), job_id=self._job.id)
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._reset_conn_locked()
                cancelled = _runner.is_job_cancelled(self._get_conn_locked(), job_id=self._job.id)

            self._last_cancel_check_at = time.monotonic()
            return cancelled

    def is_job_cancelled_or_deleted(self) -> bool:
        return self.run(lambda conn: _runner.is_job_cancelled(conn, job_id=self._job.id))

    def start_background_renewer(self) -> None:
        if self._renew_thread is not None:
            return
        self._stop_event.clear()

        def _renew_loop() -> None:
            while not self._stop_event.wait(timeout=self._heartbeat_interval_s):
                try:
                    if not self.update_progress(self._progress_pct, force=True):
                        self._stop_event.set()
                        return
                except Exception:
                    logger.warning(
                        "Background lease renewal failed for job %s",
                        self._job.id,
                        extra={"event": "lease_renew_failed", "job_id": self._job.id},
                        exc_info=True,
                    )

        self._renew_thread = threading.Thread(
            target=_renew_loop,
            name=f"trip-lease-renew-{self._job.id}",
            daemon=True,
        )
        self._renew_thread.start()

    def stop_background_renewer(self) -> None:
        self._stop_event.set()
        if self._renew_thread is not None:
            self._renew_thread.join(timeout=5.0)
            self._renew_thread = None


class _ChunkLeaseSession:
    def __init__(
        self,
        conn_factory: Callable[[], AbstractContextManager[DbConnection]],
        *,
        chunk: ClaimedChunk,
        lease_seconds: int,
        heartbeat_interval_s: float,
    ) -> None:
        self._conn_factory = conn_factory
        self._chunk = chunk
        self._lease_seconds = lease_seconds
        self._heartbeat_interval_s = heartbeat_interval_s
        self._lock = threading.Lock()
        self._stack = ExitStack()
        self._conn: DbConnection | None = None
        self._last_heartbeat_at: float | None = None
        self._lease_lost = False
        self._stop_event = threading.Event()
        self._renew_thread: threading.Thread | None = None

    def __enter__(self) -> _ChunkLeaseSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop_background_renewer()
        with self._lock:
            self._conn = None
            self._stack.close()

    def _get_conn_locked(self) -> DbConnection:
        if self._conn is None:
            self._conn = self._stack.enter_context(self._conn_factory())
        return self._conn

    def _reset_conn_locked(self) -> None:
        self._conn = None
        self._stack.close()
        self._stack = ExitStack()

    def run[T](self, fn: Callable[[DbConnection], T]) -> T:
        with self._lock:
            try:
                return fn(self._get_conn_locked())
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._reset_conn_locked()
                return fn(self._get_conn_locked())

    def renew_lease(self, *, force: bool = False) -> bool:
        with self._lock:
            if self._lease_lost:
                return False
            now = time.monotonic()
            if (
                not force
                and self._last_heartbeat_at is not None
                and (now - self._last_heartbeat_at) < self._heartbeat_interval_s
            ):
                return True

            def _do_renew(conn: DbConnection) -> bool:
                if _runner.is_job_cancelled(conn, job_id=self._chunk.render_job_id):
                    return False
                return update_chunk_progress(
                    conn,
                    chunk_id=self._chunk.id,
                    attempt_count=self._chunk.attempt_count,
                    lease_seconds=self._lease_seconds,
                )

            try:
                ok = _do_renew(self._get_conn_locked())
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._reset_conn_locked()
                ok = _do_renew(self._get_conn_locked())

            self._last_heartbeat_at = time.monotonic()
            if not ok:
                self._lease_lost = True
            return ok

    def on_render_progress(self, _completed_frames: int, _total_frames: int) -> bool:
        return self.renew_lease(force=False)

    def is_cancelled(self) -> bool:
        with self._lock:
            if self._lease_lost:
                return True
            now = time.monotonic()
            if (
                self._last_heartbeat_at is not None
                and (now - self._last_heartbeat_at) < self._heartbeat_interval_s
            ):
                return False
            try:
                cancelled = _runner.is_job_cancelled(
                    self._get_conn_locked(), job_id=self._chunk.render_job_id
                )
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._reset_conn_locked()
                cancelled = _runner.is_job_cancelled(
                    self._get_conn_locked(), job_id=self._chunk.render_job_id
                )
            self._last_heartbeat_at = time.monotonic()
            return cancelled

    def start_background_renewer(self) -> None:
        if self._renew_thread is not None:
            return
        self._stop_event.clear()

        def _loop() -> None:
            while not self._stop_event.wait(timeout=self._heartbeat_interval_s):
                try:
                    if not self.renew_lease(force=True):
                        self._stop_event.set()
                        return
                except Exception:
                    logger.warning(
                        "Background chunk lease renewal failed for chunk %s",
                        self._chunk.id,
                        extra={
                            "event": "lease_renew_failed",
                            "job_id": self._chunk.render_job_id,
                            "chunk_id": self._chunk.id,
                        },
                        exc_info=True,
                    )

        self._renew_thread = threading.Thread(
            target=_loop,
            name=f"trip-chunk-renew-{self._chunk.id}",
            daemon=True,
        )
        self._renew_thread.start()

    def stop_background_renewer(self) -> None:
        self._stop_event.set()
        if self._renew_thread is not None:
            self._renew_thread.join(timeout=5.0)
            self._renew_thread = None
