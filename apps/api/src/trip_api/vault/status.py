"""Vault sync status payload and progress estimates."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from trip_api.config import Settings
from trip_api.db import (
    OAuthConnection,
    VaultActivity,
    VaultSyncState,
)
from trip_api.deps import ensure_utc
from trip_api.schemas import (
    VaultRateLimitOut,
    VaultSyncMode,
    VaultSyncPhase,
    VaultSyncStatus,
    VaultSyncStatusOut,
)
from trip_api.vault.state import compute_manual_sync_budget

logger = logging.getLogger(__name__)


def _compute_progress_pct(state: VaultSyncState | None) -> float | None:
    if state is None or state.status == "idle":
        return None
    if state.status == "completed" or state.phase == "completed":
        return 100.0
    if state.phase == "discovering_pages":
        return 5.0
    if state.phase == "computing_tiles":
        return 95.0
    est = state.estimated_total_activities
    if est is not None and est > 0:
        ratio = min(1.0, float(state.total_scanned) / float(est))
        return round(min(99.0, 10.0 + 75.0 * ratio), 1)
    return None


def _compute_eta_seconds(state: VaultSyncState | None, now_utc: datetime) -> int | None:
    if state is None:
        return None
    if state.status not in {"running", "queued"} or state.phase != "importing_activities":
        return None
    est = state.estimated_total_activities
    if est is None or est <= state.total_scanned or state.total_scanned < 50:
        return None
    if state.started_at is None:
        return None
    elapsed_s = max(1.0, (now_utc - ensure_utc(state.started_at)).total_seconds())
    rate = float(state.total_scanned) / elapsed_s
    if rate <= 0.0:
        return None
    remaining = est - state.total_scanned
    return max(1, int(round(remaining / rate)))


def _format_phase_label(
    state: VaultSyncState | None,
    retry_in_seconds: int | None,
) -> str:
    if state is None or state.phase == "idle":
        return "Ready to sync"
    if state.phase == "discovering_pages":
        return "Discovering Strava history..."
    if state.phase == "importing_activities":
        page_num = max(1, int(state.current_page))
        if state.estimated_total_activities and state.estimated_total_activities > 0:
            return (
                f"Importing activities (page {page_num}) — "
                f"{state.total_scanned:,} / {state.estimated_total_activities:,}"
            )
        return f"Importing activities (page {page_num}) — {state.total_scanned:,} processed"
    if state.phase == "computing_tiles":
        if state.estimated_total_activities and state.estimated_total_activities > 0:
            return (
                f"Computing Z14 Explorer tiles "
                f"({state.tiles_computed_count:,} / {state.estimated_total_activities:,})..."
            )
        return f"Computing Z14 Explorer tiles ({state.tiles_computed_count:,})..."
    if state.phase == "rate_limit_paused":
        if retry_in_seconds is not None:
            mins, secs = divmod(retry_in_seconds, 60)
            return f"Strava rate limit pause — resumes in {mins:02d}:{secs:02d}"
        return "Strava rate limit pause — waiting for quota reset"
    if state.phase == "completed":
        return f"Sync complete — {state.total_upserted:,} imported"
    return state.last_error or "Sync failed"


def build_vault_sync_status(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> VaultSyncStatusOut:
    """Assemble the full live transparent `VaultSyncStatusOut` snapshot for a user."""
    now_utc = ensure_utc(now) if now is not None else datetime.now(UTC)

    conn = db.scalar(
        select(OAuthConnection).where(
            OAuthConnection.user_id == user_id,
            OAuthConnection.provider == "strava",
        )
    )
    state = db.scalar(
        select(VaultSyncState).where(
            VaultSyncState.user_id == user_id,
            VaultSyncState.provider == "strava",
        )
    )

    total_activities = int(
        db.scalar(select(func.count(VaultActivity.id)).where(VaultActivity.user_id == user_id)) or 0
    )
    gps_activities = int(
        db.scalar(
            select(func.count(VaultActivity.id)).where(
                VaultActivity.user_id == user_id,
                VaultActivity.has_gps.is_(True),
            )
        )
        or 0
    )
    indoor_activities = int(
        db.scalar(
            select(func.count(VaultActivity.id)).where(
                VaultActivity.user_id == user_id,
                VaultActivity.is_indoor_virtual.is_(True),
            )
        )
        or 0
    )

    retry_in_seconds: int | None = None
    if state is not None and state.status == "rate_limited" and state.next_retry_at is not None:
        retry_in_seconds = max(0, int((ensure_utc(state.next_retry_at) - now_utc).total_seconds()))

    short_used = state.rate_limit_short_used if state is not None else None
    short_limit = state.rate_limit_short_limit if state is not None else None
    daily_used = state.rate_limit_daily_used if state is not None else None
    daily_limit = state.rate_limit_daily_limit if state is not None else None

    short_usage_str = (
        f"{short_used}/{short_limit}"
        if short_used is not None and short_limit is not None
        else None
    )
    daily_usage_str = (
        f"{daily_used}/{daily_limit}"
        if daily_used is not None and daily_limit is not None
        else None
    )

    webhook_active = bool(
        conn is not None
        and (settings.strava_verify_token or settings.strava_webhook_subscription_id)
    )
    budget = compute_manual_sync_budget(db, settings, user_id=user_id, now=now_utc)

    return VaultSyncStatusOut(
        connected=conn is not None,
        athlete_id=conn.external_athlete_id if conn is not None else None,
        status=cast(VaultSyncStatus, state.status if state is not None else "idle"),
        phase=cast(VaultSyncPhase, state.phase if state is not None else "idle"),
        phase_label=_format_phase_label(state, retry_in_seconds),
        mode=cast(VaultSyncMode, state.mode if state is not None else "incremental"),
        progress_pct=_compute_progress_pct(state),
        current_page=int(state.current_page) if state is not None else 0,
        processed_activities=int(state.total_scanned) if state is not None else 0,
        estimated_total_activities=state.estimated_total_activities if state is not None else None,
        imported_count=int(state.total_upserted) if state is not None else 0,
        skipped_existing_count=int(state.total_skipped_existing) if state is not None else 0,
        skipped_no_gps_count=int(state.total_skipped_no_gps) if state is not None else 0,
        failed_count=int(state.total_failed) if state is not None else 0,
        tiles_computed_count=int(state.tiles_computed_count) if state is not None else 0,
        vault_version=int(state.vault_version) if state is not None else 1,
        total_activities=total_activities,
        gps_activities=gps_activities,
        indoor_activities=indoor_activities,
        started_at=ensure_utc(state.started_at) if state and state.started_at else None,
        backfill_completed_at=(
            ensure_utc(state.backfill_completed_at)
            if state and state.backfill_completed_at
            else None
        ),
        last_synced_at=ensure_utc(state.last_synced_at) if state and state.last_synced_at else None,
        next_retry_at=ensure_utc(state.next_retry_at) if state and state.next_retry_at else None,
        rate_limit_retry_in_seconds=retry_in_seconds,
        eta_seconds=_compute_eta_seconds(state, now_utc),
        rate_limit=VaultRateLimitOut(
            short_used=short_used,
            short_limit=short_limit,
            daily_used=daily_used,
            daily_limit=daily_limit,
        ),
        strava_short_usage=short_usage_str,
        strava_daily_usage=daily_usage_str,
        webhook_active=webhook_active,
        last_error=state.last_error if state is not None else None,
        manual_sync_limit=budget.limit,
        manual_sync_remaining=budget.remaining,
        manual_sync_reset_at=budget.reset_at,
    )
