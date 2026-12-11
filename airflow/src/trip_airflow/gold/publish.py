"""Upload of a validated per-user Gold DuckDB to the object store."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

from trip_object_store import (
    ObjectStore,
    S3ObjectStore,
    gold_user_candidate_key,
    gold_user_key,
)

from trip_airflow.gold.layout import user_gold_db_path
from trip_airflow.gold.validate import _validate_gold_db
from trip_airflow.runtime import resolve_gold_output_dir

logger = logging.getLogger(__name__)


def publish_gold_duckdb(
    store: ObjectStore,
    user_id: uuid.UUID,
    *,
    gold_dir: Path | str | None = None,
    dbt_project_dir: Path | None = None,
) -> dict[str, Any]:
    """Publish one user's validated Gold DuckDB when the store is S3; local stores are a no-op.

    The local file is validated first, then uploaded as a versioned candidate and copied onto the
    canonical key server-side, so readers never see a partial object. The candidate is removed
    whether or not the copy succeeded.
    """
    target_db = user_gold_db_path(resolve_gold_output_dir(gold_dir), user_id)
    if not target_db.is_file():
        raise FileNotFoundError(f"Gold DuckDB not found at {target_db}")
    # Without a shared volume the API reads Gold only from S3, so a build that is not
    # uploaded would leave it serving a stale DB. Upload failures must fail the task.
    if not isinstance(store, S3ObjectStore):
        return {"published": False}
    _validate_gold_db(target_db, expected_stage_count=None, dbt_project_dir=dbt_project_dir)
    key = gold_user_key(user_id)
    candidate = gold_user_candidate_key(user_id, uuid.uuid4())
    try:
        store.put_file(candidate, target_db)
        store.copy(candidate, key)
    finally:
        try:
            store.delete(candidate)
        except Exception:
            logger.warning("Failed to delete Gold candidate %s", candidate)
    return {"published": True, "key": key}
