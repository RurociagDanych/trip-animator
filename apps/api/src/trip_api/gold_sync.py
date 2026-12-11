"""Synchronize one user's Gold DuckDB from S3 to local ephemeral storage."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
from botocore.exceptions import ClientError
from trip_object_store import ObjectStore, S3ObjectStore, gold_user_key, is_not_found_error

from trip_api.config import Settings

logger = logging.getLogger(__name__)

_STREAM_CHUNK_BYTES = 64 * 1024


@dataclass(slots=True)
class _GoldSyncState:
    last_check_mono: float
    cached_etag: str | None


# The registry lock only guards the two dicts; downloads run under the per-user lock so a slow
# download for one user never delays another user.
_registry_lock = threading.Lock()
_user_locks: dict[uuid.UUID, threading.Lock] = {}
_sync_states: dict[tuple[str, uuid.UUID, Path], _GoldSyncState] = {}


def reset_gold_sync_cache() -> None:
    """Clear in-process Gold DuckDB ETag/TTL sync state (intended for tests)."""
    with _registry_lock:
        _sync_states.clear()
        _user_locks.clear()


def _user_lock(user_id: uuid.UUID) -> threading.Lock:
    with _registry_lock:
        return _user_locks.setdefault(user_id, threading.Lock())


def gold_local_path(settings: Settings, user_id: uuid.UUID) -> Path:
    """Return the local Gold DuckDB path of one user; the id is typed so no input forms a path."""
    if not isinstance(user_id, uuid.UUID):
        raise TypeError(f"user_id must be a uuid.UUID, got {type(user_id).__name__}")
    return Path(settings.gold_output_dir) / "users" / str(user_id) / "trip_analytics.duckdb"


def _nearest_existing_dir(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return None


def _set_state(key: tuple[str, uuid.UUID, Path], checked: float, etag: str | None) -> None:
    with _registry_lock:
        _sync_states[key] = _GoldSyncState(last_check_mono=checked, cached_etag=etag)


def _write_stream_to_file(body_stream: Any, dest_path: Path) -> None:
    iter_chunks = getattr(body_stream, "iter_chunks", None)
    with dest_path.open("wb") as fh:
        if callable(iter_chunks):
            for chunk in iter_chunks(chunk_size=_STREAM_CHUNK_BYTES):
                if chunk:
                    fh.write(chunk)
        else:
            data = body_stream.read()
            if data:
                fh.write(data)


def forget_local_gold(settings: Settings, user_id: uuid.UUID) -> None:
    """Remove this process's local Gold copy of a deleted user; best effort, never raises.

    Only an S3 backend with a writable Gold directory is touched, so the read-only volume that
    Airflow writes in Compose is left alone. Other API replicas keep their own copies.
    """
    try:
        if settings.object_store_backend != "s3":
            return
        user_dir = gold_local_path(settings, user_id).parent
        existing_dir = _nearest_existing_dir(user_dir)
        if existing_dir is None or not os.access(existing_dir, os.W_OK):
            return
        with _user_lock(user_id):
            shutil.rmtree(user_dir, ignore_errors=False)
        with _registry_lock:
            for state_key in [key for key in _sync_states if key[1] == user_id]:
                del _sync_states[state_key]
            _user_locks.pop(user_id, None)
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.warning("Could not remove a deleted user's local Gold copy (%s)", type(exc).__name__)


def ensure_local_gold_duckdb(store: ObjectStore, settings: Settings, user_id: uuid.UUID) -> Path:
    """Return the local Gold DuckDB path of `user_id`, syncing that user's object on ETag changes.

    The file and object key derive only from `user_id`, so no call can open another user's Gold.
    """
    target_path = gold_local_path(settings, user_id)
    object_key = gold_user_key(user_id)
    if settings.object_store_backend != "s3":
        return target_path

    if not isinstance(store, S3ObjectStore):
        s3_client = getattr(store, "client", None)
        s3_bucket = getattr(store, "bucket", None)
        if s3_client is None or not s3_bucket:
            return target_path
    else:
        s3_client = store.client
        s3_bucket = store.bucket

    existing_dir = _nearest_existing_dir(target_path.parent)
    if existing_dir is not None and not os.access(existing_dir, os.W_OK):
        # Preserve read-only shared volume mounts (e.g., Docker Compose gold_data:/data/gold:ro).
        return target_path

    cache_key = (str(s3_bucket), user_id, target_path)

    with _user_lock(user_id):
        now = time.monotonic()
        with _registry_lock:
            state = _sync_states.get(cache_key)
        if (
            target_path.is_file()
            and settings.gold_sync_interval_s > 0.0
            and state is not None
            and (now - state.last_check_mono) < settings.gold_sync_interval_s
        ):
            return target_path

        try:
            head = s3_client.head_object(Bucket=str(s3_bucket), Key=object_key)
        except ClientError as exc:
            if is_not_found_error(exc):
                _set_state(cache_key, time.monotonic(), None)
                return target_path
            logger.warning(
                "Gold DuckDB S3 head_object failed (%s); using local path if present",
                type(exc).__name__,
            )
            return target_path
        except Exception as exc:
            logger.warning(
                "Gold DuckDB S3 head_object failed (%s); using local path if present",
                type(exc).__name__,
            )
            return target_path

        remote_etag = str(head.get("ETag") or "").strip() or None
        if (
            target_path.is_file()
            and state is not None
            and remote_etag is not None
            and state.cached_etag == remote_etag
        ):
            state.last_check_mono = time.monotonic()
            return target_path

        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.parent / f".trip_analytics.duckdb.tmp.{uuid.uuid4().hex}"
        body_stream: Any = None
        try:
            resp = s3_client.get_object(Bucket=str(s3_bucket), Key=object_key)
            body_stream = resp["Body"]
            _write_stream_to_file(body_stream, tmp_path)

            con = duckdb.connect(str(tmp_path), read_only=True)
            try:
                con.execute("SELECT 1").fetchone()
            finally:
                con.close()

            os.replace(tmp_path, target_path)
            resolved_etag = remote_etag or (str(resp.get("ETag") or "").strip() or None)
            _set_state(cache_key, time.monotonic(), resolved_etag)
        except ClientError as exc:
            if is_not_found_error(exc):
                _set_state(cache_key, time.monotonic(), None)
            else:
                logger.warning(
                    "Gold DuckDB S3 get_object failed (%s); serving stale local file if present",
                    type(exc).__name__,
                )
        except Exception as exc:
            logger.warning(
                "Gold DuckDB sync failed (%s); serving stale local file if present",
                type(exc).__name__,
            )
        finally:
            if body_stream is not None:
                close_fn = getattr(body_stream, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception as close_exc:
                        logger.debug(
                            "Ignoring Gold DuckDB S3 stream close error: %s",
                            type(close_exc).__name__,
                        )
            tmp_path.unlink(missing_ok=True)

    return target_path
