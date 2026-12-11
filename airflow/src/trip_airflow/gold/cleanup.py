"""Removal of Gold files and objects for deleted users, orphan directories and the legacy file."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_api.db import User
from trip_object_store import LEGACY_SHARED_GOLD_KEY, ObjectStore, gold_user_prefix

from trip_airflow.gold.layout import (
    GOLD_DB_FILE,
    SILVER_CACHE_DIR,
    USERS_DIR_NAME,
    user_gold_dir,
)
from trip_airflow.gold.silver_cache import MANIFEST_FILE
from trip_airflow.runtime import resolve_gold_output_dir

logger = logging.getLogger(__name__)


def delete_user_gold(
    store: ObjectStore, user_id: uuid.UUID, *, gold_dir: Path | str | None = None
) -> None:
    """Delete one user's local Gold directory and every object under the user's Gold prefix."""
    shutil.rmtree(user_gold_dir(resolve_gold_output_dir(gold_dir), user_id), ignore_errors=True)
    # The prefix ends with a slash and holds the full UUID, so no other user's key can match.
    for info in list(store.iter_objects(gold_user_prefix(user_id))):
        store.delete(info.key)


def remove_orphan_user_dirs(db: Session, gold_dir: Path | str | None = None) -> list[str]:
    """Remove local per-user Gold directories whose user no longer exists; return their names.

    An empty users table removes nothing, because it points at a wrong or wiped database rather
    than at every account having been deleted. Names that are not canonical UUIDs are ignored.
    """
    users_root = resolve_gold_output_dir(gold_dir) / USERS_DIR_NAME
    if not users_root.is_dir():
        return []
    existing = {str(user_id) for user_id in db.scalars(select(User.id)).all()}
    db.rollback()
    if not existing:
        logger.warning("Skipping the orphan Gold directory sweep: the users table is empty")
        return []
    removed: list[str] = []
    for entry in sorted(users_root.iterdir()):
        try:
            canonical = str(uuid.UUID(entry.name))
        except ValueError:
            continue
        if canonical != entry.name or entry.is_symlink() or not entry.is_dir():
            continue
        if canonical not in existing:
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


def remove_legacy_shared_gold(
    store: ObjectStore, *, gold_dir: Path | str | None = None
) -> dict[str, Any]:
    """Delete the pre-migration shared Gold object and local files; safe to run repeatedly."""
    root = resolve_gold_output_dir(gold_dir)
    local_removed = False
    for name in (GOLD_DB_FILE, f"{GOLD_DB_FILE}.wal", MANIFEST_FILE):
        path = root / name
        if path.is_file() or path.is_symlink():
            path.unlink()
            local_removed = True
    # Interrupted legacy builds and API syncs leave temp files at the root of the Gold directory.
    for leftover in root.glob(f".{GOLD_DB_FILE}.tmp.*"):
        if leftover.is_file() or leftover.is_symlink():
            leftover.unlink()
            local_removed = True
    cache = root / SILVER_CACHE_DIR
    if cache.is_dir():
        shutil.rmtree(cache)
        local_removed = True
    object_removed = store.exists(LEGACY_SHARED_GOLD_KEY)
    if object_removed:
        store.delete(LEGACY_SHARED_GOLD_KEY)
    return {"object_removed": object_removed, "local_removed": local_removed}
