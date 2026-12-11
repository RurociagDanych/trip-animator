"""Upload of a validated Gold DuckDB to the object store."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from trip_object_store import GOLD_DUCKDB_KEY, ObjectStore, S3ObjectStore

from trip_airflow.runtime import resolve_gold_output_dir


def publish_gold_duckdb(
    store: ObjectStore,
    *,
    key: str = GOLD_DUCKDB_KEY,
    gold_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Upload the validated Gold DuckDB to `key` when the store is S3; local stores are a no-op."""
    target_db = resolve_gold_output_dir(gold_dir) / "trip_analytics.duckdb"
    if not target_db.is_file():
        raise FileNotFoundError(f"Gold DuckDB not found at {target_db}")
    # Without a shared volume the API reads Gold only from S3, so a build that is not
    # uploaded would leave it serving a stale DB. Upload failures must fail the task.
    if isinstance(store, S3ObjectStore):
        store.put_file(key, target_db)
        return {"published": True, "key": key}
    return {"published": False}
