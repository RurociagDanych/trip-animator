"""Bounded background verification of library tracks that lack a stored reuse verification."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from time import monotonic

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, load_only, sessionmaker
from trip_object_store import ObjectStore

from trip_api.db import VaultActivity
from trip_api.reuse_preview import (
    CheckedSource,
    checked_source,
    reuse_fingerprint,
    store_verification_results,
)
from trip_api.routers.library_projects import standalone_original

logger = logging.getLogger(__name__)

# A broken original would otherwise be re-read every minute; an hour also outlasts most repairs.
RETRY_AFTER = timedelta(hours=1)


def backfill_reuse_verifications(
    session_factory: sessionmaker[Session],
    store: ObjectStore,
    *,
    batch_size: int,
    budget_s: float,
    now: datetime | None = None,
) -> dict[str, int]:
    """Verify up to batch_size unverified tracks within budget_s and store the outcomes."""
    current = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    with session_factory() as db:
        # Rows with a stored fingerprint cannot be filtered in SQL (it is computed in Python), so
        # read only the columns it and standalone_original need; NULL ones sort first.
        rows = db.scalars(
            select(VaultActivity)
            .options(
                load_only(
                    VaultActivity.id,
                    VaultActivity.user_id,
                    VaultActivity.name,
                    VaultActivity.activity_type,
                    VaultActivity.started_at,
                    VaultActivity.source_provider,
                    VaultActivity.strava_activity_id,
                    VaultActivity.external_activity_id,
                    VaultActivity.bronze_object_key,
                    VaultActivity.silver_object_key,
                    VaultActivity.source_sha256,
                    VaultActivity.reuse_verified_fingerprint,
                    VaultActivity.reuse_verify_failed_at,
                )
            )
            .where(
                VaultActivity.has_gps.is_(True),
                VaultActivity.disconnected_at.is_(None),
                VaultActivity.source_provider == "strava",
                VaultActivity.bronze_object_key.is_not(None),
                VaultActivity.silver_object_key.is_not(None),
                VaultActivity.source_sha256.is_not(None),
                or_(
                    VaultActivity.reuse_verify_failed_at.is_(None),
                    VaultActivity.reuse_verify_failed_at < current - RETRY_AFTER,
                ),
            )
            .order_by(
                VaultActivity.reuse_verified_fingerprint.is_not(None),
                VaultActivity.reuse_verify_failed_at.is_not(None),
                VaultActivity.id,
            )
            .execution_options(yield_per=500)
        )
        candidates: list[VaultActivity] = []
        for row in rows:
            if row.reuse_verified_fingerprint != reuse_fingerprint(row):
                candidates.append(row)
                if len(candidates) >= batch_size:
                    break
        db.expunge_all()
    # No transaction is open from here until the results are stored.
    verified: dict[uuid.UUID, CheckedSource] = {}
    failed: dict[uuid.UUID, CheckedSource] = {}
    deadline = monotonic() + budget_s
    for activity in candidates:
        if monotonic() >= deadline:
            break
        checked = checked_source(activity)
        try:
            ok = standalone_original(store, activity) is not None
        except (OSError, BotoCoreError, ClientError):
            # An unavailable store would fail every row: stop instead of marking the batch.
            logger.warning("Reuse backfill stopped on an object store error", exc_info=True)
            break
        except Exception:
            # A row-specific error must not block the rows behind it on every run.
            logger.warning("Reuse backfill failed for %s", activity.id, exc_info=True)
            ok = False
        (verified if ok else failed)[activity.id] = checked
    with session_factory() as db:
        store_verification_results(db, verified, failed, now=current)
    return {"verified": len(verified), "failed": len(failed)}
