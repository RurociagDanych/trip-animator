"""Local directory layout of the per-user Gold DuckDB files."""

from __future__ import annotations

import uuid
from pathlib import Path

USERS_DIR_NAME = "users"
GOLD_DB_FILE = "trip_analytics.duckdb"
SILVER_CACHE_DIR = ".silver_cache"


def _require_uuid(user_id: object) -> uuid.UUID:
    # A typed id keeps user-controlled text out of filesystem paths.
    if not isinstance(user_id, uuid.UUID):
        raise TypeError(f"user_id must be a uuid.UUID, got {type(user_id).__name__}")
    return user_id


def user_gold_dir(gold_dir: Path, user_id: uuid.UUID) -> Path:
    """Return the directory that holds one user's Gold DuckDB and Silver cache."""
    return gold_dir / USERS_DIR_NAME / str(_require_uuid(user_id))


def user_gold_db_path(gold_dir: Path, user_id: uuid.UUID) -> Path:
    """Return the path of one user's served Gold DuckDB file."""
    return user_gold_dir(gold_dir, user_id) / GOLD_DB_FILE


def user_silver_cache_dir(gold_dir: Path, user_id: uuid.UUID) -> Path:
    """Return the Silver Parquet cache directory of one user."""
    return user_gold_dir(gold_dir, user_id) / SILVER_CACHE_DIR
