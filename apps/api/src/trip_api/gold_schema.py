"""Gold DuckDB schema version gate shared by the Gold-backed endpoints."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import duckdb

GOLD_SCHEMA_MIN_VERSION = 1

logger = logging.getLogger(__name__)
_warned: set[tuple[str, int | None]] = set()
_warned_lock = threading.Lock()


def reset_warned_versions() -> None:
    """Forget which (path, version) pairs were already logged."""
    with _warned_lock:
        _warned.clear()


def read_gold_schema_version(con: duckdb.DuckDBPyConnection) -> int | None:
    """Return the version in `gold_schema_info`, or None when the table or its row is missing."""
    try:
        row = con.execute("SELECT MAX(schema_version) FROM gold_schema_info").fetchone()
    except duckdb.CatalogException:
        return None
    return int(row[0]) if row is not None and row[0] is not None else None


def gold_schema_supported(con: duckdb.DuckDBPyConnection, path: Path) -> bool:
    """Return whether the Gold DB behind `con` has a schema this API can query.

    Reads the version on every call because the file is replaced in place. Logs one warning
    per (path, version) when it is missing or older than `GOLD_SCHEMA_MIN_VERSION`.
    """
    version = read_gold_schema_version(con)
    if version is not None and version >= GOLD_SCHEMA_MIN_VERSION:
        return True
    key = (str(path), version)
    with _warned_lock:
        first = key not in _warned
        _warned.add(key)
    if first:
        logger.warning(
            "Gold DuckDB %s has schema version %s, the API needs at least %d; "
            "Gold-backed results are unavailable until the dbt Gold pipeline rebuilds it",
            path,
            "missing" if version is None else version,
            GOLD_SCHEMA_MIN_VERSION,
        )
    return False
