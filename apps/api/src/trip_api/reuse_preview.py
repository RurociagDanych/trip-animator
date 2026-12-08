"""Persistent, advisory record of verified standalone library tracks."""

from __future__ import annotations

import hashlib
import threading
import uuid
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from time import monotonic

from trip_api.db import VaultActivity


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


def has_valid_verification(
    activity: VaultActivity, ttl_s: int, now: datetime | None = None
) -> bool:
    """Return True when a recent stored verification matches the connected source."""
    verified_at = activity.reuse_verified_at
    if (
        not activity.has_gps
        or activity.disconnected_at is not None
        or verified_at is None
        or activity.reuse_verified_fingerprint != reuse_fingerprint(activity)
    ):
        return False
    if verified_at.tzinfo is None:
        verified_at = verified_at.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - verified_at < timedelta(seconds=ttl_s)


_FAILURE_TTL_S = 600.0
_FAILURE_CAP = 4096
_failures: OrderedDict[tuple[uuid.UUID, str], float] = OrderedDict()
_failures_lock = threading.Lock()


def record_verification_failure(activity: VaultActivity) -> None:
    """Remember that verifying this source just failed, so retries queue behind fresh items."""
    with _failures_lock:
        _failures[(activity.id, reuse_fingerprint(activity))] = monotonic()
        _failures.move_to_end((activity.id, reuse_fingerprint(activity)))
        while len(_failures) > _FAILURE_CAP:
            _failures.popitem(last=False)


def recently_failed(activity: VaultActivity) -> bool:
    """Return True when verifying this exact source failed within the last few minutes."""
    key = (activity.id, reuse_fingerprint(activity))
    with _failures_lock:
        failed_at = _failures.get(key)
        if failed_at is None:
            return False
        if monotonic() - failed_at >= _FAILURE_TTL_S:
            del _failures[key]
            return False
    return True


def verification_order(activity: VaultActivity) -> tuple[bool, bool, str]:
    """Sort key: untried sources first, then never-verified ones, then by id."""
    # A few permanently failing items must not use the whole time budget on every request.
    return (
        recently_failed(activity),
        activity.reuse_verified_at is not None,
        str(activity.id),
    )
