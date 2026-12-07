from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from trip_api.db import RenderJob, RenderJobChunk

logger = logging.getLogger(__name__)

REMOTE_BACKEND_NAME = "aws_sfn_lambda"


@dataclass(frozen=True, slots=True)
class RenderJobCleanup:
    """Objects and remote resources to release once render jobs are deleted from the DB."""

    keys_to_delete: list[str] = field(default_factory=list)
    remote_executions_to_cancel: list[str] = field(default_factory=list)
    remote_jobs_to_cleanup: list[uuid.UUID] = field(default_factory=list)


def collect_render_job_cleanup(db: Session, jobs: Iterable[RenderJob]) -> RenderJobCleanup:
    """Collect output, thumbnail, manifest and chunk keys plus remote executions for `jobs`.

    Must be called before the job and chunk rows are deleted. Only reads, so no network
    work happens while the caller holds row locks.
    """
    job_list = list(jobs)
    keys: list[str] = []
    executions: list[str] = []
    remote_jobs: list[uuid.UUID] = []
    for job in job_list:
        if job.output_object_key:
            keys.append(job.output_object_key)
        if job.thumbnail_key:
            keys.append(job.thumbnail_key)
        if job.is_chunked:
            keys.append(f"outputs/manifests/{job.id}.json")
        if job.render_backend == REMOTE_BACKEND_NAME:
            remote_jobs.append(job.id)
            if job.external_execution_id and job.status in ("queued", "running"):
                executions.append(job.external_execution_id)
    job_ids = [job.id for job in job_list]
    if job_ids:
        chunk_keys = db.scalars(
            select(RenderJobChunk.chunk_object_key).where(RenderJobChunk.render_job_id.in_(job_ids))
        ).all()
        keys.extend(key for key in chunk_keys if key)
    return RenderJobCleanup(keys, executions, remote_jobs)


def cancel_remote_renders(backend: Any, cleanup: RenderJobCleanup, *, context: str) -> None:
    """Best-effort cancel of remote executions and staging cleanup; failures are only logged."""
    for exec_id in cleanup.remote_executions_to_cancel:
        try:
            backend.cancel(exec_id)
        except Exception:
            logger.warning("Failed to cancel remote render execution during %s", context)
    for job_id in cleanup.remote_jobs_to_cleanup:
        try:
            backend.cleanup_staging(job_id)
        except Exception:
            logger.warning("Failed to clean up remote render staging during %s", context)
