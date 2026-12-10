"""Vault sync state rows, version bumps and manual sync budget."""

from __future__ import annotations

import logging
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from trip_api.config import Settings
from trip_api.db import (
    VaultManualSyncCharge,
    VaultSyncState,
)
from trip_api.deps import ensure_utc
from trip_api.vault.types import (
    ManualSyncBudgetSnapshot,
)

logger = logging.getLogger(__name__)


def compute_manual_sync_budget(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> ManualSyncBudgetSnapshot:
    """Compute remaining rolling-window manual Strava sync slots for a user."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    limit = settings.strava_manual_sync_limit
    window = timedelta(seconds=settings.strava_manual_sync_window_s)
    window_start = current_time - window

    active = list(
        db.scalars(
            select(VaultManualSyncCharge.created_at)
            .where(
                VaultManualSyncCharge.user_id == user_id,
                VaultManualSyncCharge.created_at > window_start,
            )
            .order_by(VaultManualSyncCharge.created_at.asc())
        ).all()
    )
    remaining = max(0, limit - len(active))
    if remaining > 0:
        return ManualSyncBudgetSnapshot(
            limit=limit,
            remaining=remaining,
            reset_at=None,
            retry_after_seconds=None,
        )

    next_free = ensure_utc(active[len(active) - limit])
    reset_at = next_free + window
    retry_after_seconds = max(1, math.ceil((reset_at - current_time).total_seconds()))
    return ManualSyncBudgetSnapshot(
        limit=limit,
        remaining=0,
        reset_at=reset_at,
        retry_after_seconds=retry_after_seconds,
    )


def get_or_create_vault_sync_state(
    db: Session,
    user_id: uuid.UUID,
    *,
    provider: str = "strava",
) -> VaultSyncState:
    state = db.scalar(
        select(VaultSyncState).where(
            VaultSyncState.user_id == user_id,
            VaultSyncState.provider == provider,
        )
    )
    if state is not None:
        return state
    state = VaultSyncState(user_id=user_id, provider=provider)
    db.add(state)
    db.flush()
    return state


def bump_user_vault_version(db: Session, user_id: uuid.UUID, *, provider: str = "strava") -> int:
    """Increment the user's VaultSyncState.vault_version and return the new version."""
    state = get_or_create_vault_sync_state(db, user_id, provider=provider)
    state.vault_version = int(state.vault_version or 1) + 1
    db.flush()
    return state.vault_version


def completed_sync_reference_at(state: VaultSyncState) -> datetime | None:
    """Return when a completed sync last finished, tolerating rows written before 0020."""
    return state.last_completed_at or state.last_synced_at or state.updated_at
