"""Persistent, advisory record of verified standalone library tracks."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from trip_api.db import VaultActivity

_LOCK_NAMESPACE = 0x52455553  # "REUS"


def reuse_fingerprint(activity: VaultActivity) -> str:
    """Hash the source identity a standalone verification depends on."""
    # updated_at is excluded: renames, hiding and syncs bump it without changing the source.
    identity = (
        activity.user_id,
        activity.id,
        activity.source_provider,
        activity.strava_activity_id,
        activity.external_activity_id,
        activity.bronze_object_key,
        activity.silver_object_key,
        activity.source_sha256,
    )
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def mark_reuse_verified(activity: VaultActivity, now: datetime) -> None:
    """Mark the activity's just-written artifacts as verified; the caller commits."""
    activity.reuse_verified_fingerprint = reuse_fingerprint(activity)
    activity.reuse_verified_at = now
    activity.reuse_verify_failed_at = None


def clear_reuse_verification(activity: VaultActivity) -> None:
    """Drop the stored verification and failure record after the artifacts were cleared."""
    activity.reuse_verified_fingerprint = None
    activity.reuse_verified_at = None
    activity.reuse_verify_failed_at = None


def has_valid_verification(activity: VaultActivity) -> bool:
    """Return True when the stored verification matches the connected source."""
    return (
        activity.has_gps
        and activity.disconnected_at is None
        and activity.reuse_verified_fingerprint is not None
        and activity.reuse_verified_fingerprint == reuse_fingerprint(activity)
    )


def verification_order(activity: VaultActivity) -> tuple[bool, str]:
    """Sort key: sources never found unavailable first, then by id."""
    # A few permanently failing items must not use the whole time budget on every request.
    return (activity.reuse_verify_failed_at is not None, str(activity.id))


def store_verification_results(
    db: Session,
    verified: dict[uuid.UUID, str],
    failed: dict[uuid.UUID, str],
    *,
    user_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> None:
    """Persist verification outcomes of the fingerprints that were checked; commits."""
    ids = [*verified, *failed]
    if not ids:
        return
    now = now or datetime.now(UTC)
    query = select(VaultActivity).where(VaultActivity.id.in_(ids))
    if user_id is not None:
        query = query.where(VaultActivity.user_id == user_id)
    for activity in db.scalars(query.execution_options(populate_existing=True)):
        current = reuse_fingerprint(activity)
        # A source changed while the objects were being read must not be marked.
        if verified.get(activity.id) == current:
            values: dict[str, object] = {
                "reuse_verified_fingerprint": current,
                "reuse_verified_at": now,
                "reuse_verify_failed_at": None,
            }
        elif failed.get(activity.id) == current:
            values = {"reuse_verify_failed_at": now}
        else:
            continue
        # Self-assign so the column's onupdate does not bump updated_at on a verification.
        db.execute(
            update(VaultActivity)
            .where(VaultActivity.id == activity.id)
            .values(**values, updated_at=VaultActivity.updated_at)
        )
    db.commit()


@contextmanager
def user_verification_lock(db: Session, user_id: uuid.UUID) -> Iterator[bool]:
    """Yield whether this request may read objects for the user; PostgreSQL only guards."""
    bind = db.get_bind()
    engine = bind if isinstance(bind, Engine) else bind.engine
    if engine.dialect.name != "postgresql":
        yield True
        return
    key = int.from_bytes(user_id.bytes[:4], "big", signed=True)
    params = {"ns": _LOCK_NAMESPACE, "key": key}
    # Autocommit keeps this connection out of a transaction for the whole I/O loop.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        acquired = bool(
            conn.execute(text("SELECT pg_try_advisory_lock(:ns, :key)"), params).scalar_one()
        )
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:ns, :key)"), params)
                except Exception:
                    conn.invalidate()
                    raise
