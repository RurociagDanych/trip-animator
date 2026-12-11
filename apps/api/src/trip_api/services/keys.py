"""Object-store key builders and prefix cleanup."""

from __future__ import annotations

import logging
import uuid

from trip_object_store import ObjectStore
from trip_telemetry import (
    CURRENT_ETL_VERSION,
)

logger = logging.getLogger(__name__)


def current_etl_version() -> int:
    return int(CURRENT_ETL_VERSION)


def new_stage_silver_key(
    project_id: uuid.UUID,
    stage_id: uuid.UUID,
    *,
    previous_key: str | None = None,
) -> str:
    """Return a rotated Silver parquet key `silver/{project_id}/{stage_id}_<hex8>.parquet`.

    When `previous_key` is provided, retries suffix generation so the returned key never
    collides with the stage's current Silver key.
    """
    for _ in range(16):
        candidate = f"silver/{project_id}/{stage_id}_{uuid.uuid4().hex[:8]}.parquet"
        if candidate != previous_key:
            return candidate
    raise RuntimeError(
        f"Could not generate a distinct Silver key for stage {stage_id} after 16 attempts"
    )


def stage_lod_cache_key(project_id: uuid.UUID, stage_id: uuid.UUID) -> str:
    return f"silver/{project_id}/{stage_id}.lod.json.gz"


def stage_chart_cache_key(project_id: uuid.UUID, stage_id: uuid.UUID) -> str:
    return f"silver/{project_id}/{stage_id}.chart.json.gz"


def delete_objects_by_prefix(store: ObjectStore, prefix: str) -> None:
    """Delete every object whose key starts with `prefix`, logging instead of raising.

    Sweeps objects that a failed best-effort delete or a crash left behind and that the
    database no longer references: Silver files of a project and the Gold prefix of a user.
    """
    try:
        keys = [info.key for info in store.iter_objects(prefix)]
    except Exception:
        logger.warning("Failed to list objects under %s", prefix)
        return
    for key in keys:
        try:
            store.delete(key)
        except Exception:
            logger.warning("Failed to delete object key %s under %s", key, prefix)


def stage_events_cache_key(project_id: uuid.UUID, stage_id: uuid.UUID) -> str:
    return f"silver/{project_id}/{stage_id}_events.parquet"
