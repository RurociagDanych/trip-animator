"""Persistent, advisory record of verified standalone library tracks."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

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
