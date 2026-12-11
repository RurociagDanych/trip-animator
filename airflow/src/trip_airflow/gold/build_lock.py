"""Postgres session advisory lock that keeps one Gold build per user at a time."""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)


def _lock_key(user_id: uuid.UUID) -> int:
    digest = hashlib.sha256(f"gold_build:{user_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def user_build_lock(engine: Engine, user_id: uuid.UUID) -> Iterator[bool]:
    """Try to take the build lock of one user; yield whether it was acquired.

    The lock lives on a dedicated autocommit connection, so it holds no row lock and no open
    transaction while dbt and S3 run. Engines other than PostgreSQL have no advisory locks and
    always report the lock as acquired.
    """
    if engine.dialect.name != "postgresql":
        yield True
        return
    key = _lock_key(user_id)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        acquired = bool(
            conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar()
        )
        yield acquired
    finally:
        try:
            if acquired:
                conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
        except Exception:
            # A connection that cannot unlock is dropped so the server releases the lock.
            logger.warning(
                "Gold build lock release failed for user %s; dropping the connection", user_id
            )
            conn.invalidate()
        finally:
            conn.close()
