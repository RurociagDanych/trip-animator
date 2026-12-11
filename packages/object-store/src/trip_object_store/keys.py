"""Object key and prefix validation shared by every backend."""

from __future__ import annotations

import uuid

# Only the migration cleanup may touch this key; reads and writes go through the per-user helpers.
LEGACY_SHARED_GOLD_KEY = "gold/trip_analytics.duckdb"
GOLD_DUCKDB_KEY = LEGACY_SHARED_GOLD_KEY
_GOLD_USERS_PREFIX = "gold/users/"
_GOLD_DB_NAME = "trip_analytics.duckdb"


class UnsafeKeyError(ValueError):
    """Raised when an object key or prefix is empty, traverses upward or is malformed."""


def _check_segments(clean: str, original: str, kind: str) -> None:
    if "\\" in clean or "\x00" in clean or ".." in clean.split("/"):
        raise UnsafeKeyError(f"Unsafe object {kind}: {original!r}")


def normalize_key(key: str) -> str:
    """Return the key without leading slashes; raise `UnsafeKeyError` if it is not allowed."""
    clean = key.lstrip("/")
    if not clean:
        raise UnsafeKeyError(f"Unsafe object key: {key!r}")
    _check_segments(clean, key, "key")
    return clean


def normalize_prefix(prefix: str) -> str:
    """Return a listing prefix without leading slashes; the empty prefix is allowed."""
    clean = prefix.lstrip("/")
    _check_segments(clean, prefix, "prefix")
    return clean


def _require_uuid(value: object, name: str) -> uuid.UUID:
    # Typed UUIDs keep user-controlled text out of object key segments.
    if not isinstance(value, uuid.UUID):
        raise TypeError(f"{name} must be a uuid.UUID, got {type(value).__name__}")
    return value


def gold_users_prefix() -> str:
    """Return the prefix that holds every per-user Gold folder."""
    return _GOLD_USERS_PREFIX


def gold_user_prefix(user_id: uuid.UUID) -> str:
    """Return the slash-terminated Gold prefix of one user; it cannot match another user."""
    return f"{_GOLD_USERS_PREFIX}{_require_uuid(user_id, 'user_id')}/"


def gold_user_key(user_id: uuid.UUID) -> str:
    """Return the canonical Gold DuckDB object key of one user."""
    return f"{gold_user_prefix(user_id)}{_GOLD_DB_NAME}"


def gold_user_candidate_key(user_id: uuid.UUID, build_id: uuid.UUID) -> str:
    """Return the versioned candidate key a build uploads before the swap to the canonical key."""
    build = _require_uuid(build_id, "build_id")
    return f"{gold_user_prefix(user_id)}candidates/{build.hex}.duckdb"
