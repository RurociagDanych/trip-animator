"""Resumable Strava Activity Vault sync engine, Z14 tile indexing, and Stage mirroring."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from trip_api.config import Settings
from trip_api.db import (
    OAuthConnection,
    User,
    VaultActivity,
    VaultManualSyncCharge,
    VaultSyncState,
)
from trip_api.deps import ensure_utc
from trip_api.schemas import (
    VaultSyncMode,
)
from trip_api.vault.backfill import (
    backfill_user_stages_to_vault,
)
from trip_api.vault.drain import (
    run_vault_sync_steps,
)
from trip_api.vault.enrichment import (
    delete_strava_vault_activity,
    upsert_strava_activity_to_vault,
    upsert_strava_gears,
)
from trip_api.vault.geometry import (
    apply_strava_track_geometry,
    prepare_vault_geometry_from_dataframe,
    prepare_vault_geometry_from_parsed_track,
)
from trip_api.vault.mirror import (
    mirror_stage_to_vault,
)
from trip_api.vault.parsing import (
    parse_filter_epoch,
)
from trip_api.vault.state import (
    bump_user_vault_version,
    completed_sync_reference_at,
    compute_manual_sync_budget,
    get_or_create_vault_sync_state,
)
from trip_api.vault.status import (
    build_vault_sync_status,
)
from trip_api.vault.strava_client import (
    compute_rate_limit_pause,
)
from trip_api.vault.tiles import (
    recompute_user_chronological_new_tiles,
)
from trip_api.vault.types import (
    VAULT_SYNC_LEASE_SECONDS,
    FullBackfillNotNeededError,
    ManualSyncBudgetExceededError,
    PreparedStageVaultGeometry,
)

__all__ = [
    "FullBackfillNotNeededError",
    "ManualSyncBudgetExceededError",
    "PreparedStageVaultGeometry",
    "VAULT_SYNC_LEASE_SECONDS",
    "apply_strava_track_geometry",
    "backfill_user_stages_to_vault",
    "build_vault_sync_status",
    "bump_user_vault_version",
    "completed_sync_reference_at",
    "compute_manual_sync_budget",
    "compute_rate_limit_pause",
    "delete_strava_vault_activity",
    "get_or_create_vault_sync_state",
    "mirror_stage_to_vault",
    "parse_filter_epoch",
    "prepare_vault_geometry_from_dataframe",
    "prepare_vault_geometry_from_parsed_track",
    "recompute_user_chronological_new_tiles",
    "run_vault_sync_steps",
    "upsert_strava_activity_to_vault",
    "upsert_strava_gears",
]

logger = logging.getLogger(__name__)


def _vault_sync_advisory_lock_key(user_id: uuid.UUID, provider: str = "strava") -> int:
    digest = hashlib.sha256(f"vault_sync:{provider}:{user_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class _VaultSyncLockUnavailableError(Exception):
    """Raised when a non-blocking vault sync lock is held by another transaction."""


def _lock_user_vault_sync_state(
    db: Session,
    user_id: uuid.UUID,
    *,
    provider: str = "strava",
    wait: bool = True,
) -> VaultSyncState | None:
    # populate_existing: a row loaded earlier in this session must not be re-checked stale.
    stmt = (
        select(VaultSyncState)
        .where(VaultSyncState.user_id == user_id, VaultSyncState.provider == provider)
        .execution_options(populate_existing=True)
    )
    if db.get_bind().dialect.name != "postgresql":
        return db.scalar(stmt)
    try:
        # Account deletion locks users before vault_sync_states; keep the same order.
        db.execute(
            select(User.id)
            .where(User.id == user_id)
            .with_for_update(read=True, key_share=True, nowait=not wait)
        )
        lock_fn = "pg_advisory_xact_lock" if wait else "pg_try_advisory_xact_lock"
        acquired = db.scalar(
            text(f"SELECT {lock_fn}(:lock_key)"),
            {"lock_key": _vault_sync_advisory_lock_key(user_id, provider)},
        )
        if not wait and not acquired:
            raise _VaultSyncLockUnavailableError
        stmt = stmt.with_for_update(nowait=not wait)
        return db.scalar(stmt)
    except OperationalError as exc:
        if not wait and getattr(exc.orig, "sqlstate", None) == "55P03":
            raise _VaultSyncLockUnavailableError from exc
        raise


def _enqueue_strava_vault_sync_locked(
    db: Session,
    *,
    user_id: uuid.UUID,
    state: VaultSyncState | None,
    resolved_mode: VaultSyncMode,
    current_time: datetime,
    after_epoch: int | None = None,
    before_epoch: int | None = None,
) -> VaultSyncState:
    if state is None:
        state = VaultSyncState(user_id=user_id, provider="strava")
        db.add(state)

    resume_cursor = (
        state.backfill_cursor_before_epoch
        if resolved_mode == "full_backfill"
        and before_epoch is None
        and state.status == "failed"
        and state.mode == "full_backfill"
        and state.backfill_completed_at is None
        else None
    )
    backfill_handover = (
        state.mode == "full_backfill"
        and state.status == "completed"
        and state.incremental_after_epoch is not None
    )
    state.mode = resolved_mode
    state.status = "queued"
    state.phase = "discovering_pages"
    state.started_at = current_time
    state.retry_count = 0
    state.current_page = 0
    state.total_scanned = 0
    state.total_upserted = 0
    state.total_skipped_existing = 0
    state.total_skipped_no_gps = 0
    state.total_failed = 0
    state.tiles_computed_count = 0
    state.estimated_total_activities = None
    state.last_error = None
    state.next_retry_at = None
    state.lease_expires_at = None

    if resolved_mode == "full_backfill":
        state.backfill_completed_at = None
        if resume_cursor is not None:
            state.backfill_cursor_before_epoch = resume_cursor
        else:
            state.backfill_cursor_before_epoch = (
                before_epoch if before_epoch is not None else int(current_time.timestamp())
            )
            state.backfill_upper_epoch = state.backfill_cursor_before_epoch
        state.incremental_after_epoch = after_epoch
    else:
        resolved_after = after_epoch
        if resolved_after is None and backfill_handover:
            resolved_after = max(0, int(state.incremental_after_epoch or 0) - 3600)
        elif resolved_after is None:
            latest_started = db.scalar(
                select(func.max(VaultActivity.started_at)).where(
                    VaultActivity.user_id == user_id,
                    VaultActivity.source_provider == "strava",
                )
            )
            if latest_started is not None:
                resolved_after = max(0, int(ensure_utc(latest_started).timestamp()) - 3600)
            elif state.backfill_completed_at is not None and (
                state.last_completed_at is not None or state.incremental_after_epoch is None
            ):
                fallback_ts = state.last_completed_at or state.backfill_completed_at
                resolved_after = max(0, int(ensure_utc(fallback_ts).timestamp()) - 3600)
            elif state.incremental_after_epoch is not None:
                resolved_after = max(0, int(state.incremental_after_epoch) - 3600)
        state.incremental_after_epoch = resolved_after
        state.backfill_cursor_before_epoch = (
            before_epoch if before_epoch is not None else int(current_time.timestamp())
        )
    return state


def start_or_resume_strava_vault_sync_with_result(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    mode: str = "incremental",
    after: str | None = None,
    before: str | None = None,
    inline_first_page: bool = True,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    now: datetime | None = None,
    charge_manual_budget: bool = False,
) -> tuple[VaultSyncState, bool]:
    """Durably enqueue a Strava sync and return `(state, enqueued)`."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    resolved_mode: VaultSyncMode = (
        "full_backfill" if mode in {"full", "full_backfill"} else "incremental"
    )

    after_epoch = parse_filter_epoch(after, end_of_day=False) if after is not None else None
    before_epoch = parse_filter_epoch(before, end_of_day=True) if before is not None else None
    if after_epoch is not None and before_epoch is not None and after_epoch > before_epoch:
        raise ValueError("'after' filter must be <= 'before' filter")

    conn = db.scalar(
        select(OAuthConnection).where(
            OAuthConnection.user_id == user_id,
            OAuthConnection.provider == "strava",
        )
    )
    if conn is None:
        raise LookupError("Strava account is not connected")

    state = _lock_user_vault_sync_state(db, user_id, provider="strava")
    # Active/waiting work is authoritative: repeated requests must not erase its
    # cursor, progress, retry deadline, or lease, nor charge manual sync budget.
    if state is not None and state.status in {"queued", "running", "rate_limited"}:
        db.rollback()
        return state, False

    if (
        charge_manual_budget
        and mode in {"full", "full_backfill"}
        and state is not None
        and state.backfill_completed_at is not None
    ):
        db.rollback()
        raise FullBackfillNotNeededError

    if charge_manual_budget:
        budget = compute_manual_sync_budget(db, settings, user_id=user_id, now=current_time)
        if budget.remaining == 0:
            db.rollback()
            assert budget.reset_at is not None and budget.retry_after_seconds is not None
            raise ManualSyncBudgetExceededError(
                limit=budget.limit,
                window_seconds=settings.strava_manual_sync_window_s,
                reset_at=budget.reset_at,
                retry_after_seconds=budget.retry_after_seconds,
            )
        window_start = current_time - timedelta(seconds=settings.strava_manual_sync_window_s)
        db.execute(
            delete(VaultManualSyncCharge).where(
                VaultManualSyncCharge.user_id == user_id,
                VaultManualSyncCharge.created_at <= window_start,
            )
        )
        db.add(VaultManualSyncCharge(user_id=user_id, created_at=current_time))

    if resolved_mode == "incremental" and (state is None or state.backfill_completed_at is None):
        resolved_mode = "full_backfill"

    state = _enqueue_strava_vault_sync_locked(
        db,
        user_id=user_id,
        state=state,
        resolved_mode=resolved_mode,
        current_time=current_time,
        after_epoch=after_epoch,
        before_epoch=before_epoch,
    )
    db.commit()
    return state, True


def start_or_resume_strava_vault_sync(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    mode: str = "incremental",
    after: str | None = None,
    before: str | None = None,
    inline_first_page: bool = True,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    now: datetime | None = None,
    charge_manual_budget: bool = False,
) -> VaultSyncState:
    """Durably enqueue a Strava sync; provider requests belong to the worker only."""
    state, _enqueued = start_or_resume_strava_vault_sync_with_result(
        db,
        settings,
        user_id=user_id,
        mode=mode,
        after=after,
        before=before,
        inline_first_page=inline_first_page,
        http_client_factory=http_client_factory,
        now=now,
        charge_manual_budget=charge_manual_budget,
    )
    return state


def enqueue_login_strava_vault_sync(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> bool:
    """Best-effort enqueue of a Strava Vault sync on explicit login (no manual charge)."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    try:
        if db.get_bind().dialect.name == "postgresql":
            # An uncommitted first-row insert by another writer is only visible as a wait.
            db.execute(text("SET LOCAL lock_timeout = '200ms'"))
        conn = db.scalar(
            select(OAuthConnection).where(
                OAuthConnection.user_id == user_id,
                OAuthConnection.provider == "strava",
            )
        )
        if conn is None:
            db.rollback()
            return False

        state = _lock_user_vault_sync_state(db, user_id, provider="strava", wait=False)
        if state is None or (
            state.status in {"idle", "completed"} and state.backfill_completed_at is None
        ):
            _enqueue_strava_vault_sync_locked(
                db,
                user_id=user_id,
                state=state,
                resolved_mode="full_backfill",
                current_time=current_time,
            )
            db.commit()
            return True

        if state.status in {"queued", "running", "rate_limited"}:
            db.rollback()
            return False

        if state.backfill_completed_at is None:
            db.rollback()
            return False

        cooldown = timedelta(seconds=settings.strava_login_sync_cooldown_s)
        if cooldown > timedelta(0):
            completed_ref = (
                completed_sync_reference_at(state)
                if state.status == "completed"
                else state.last_completed_at
            )
            if completed_ref is not None and ensure_utc(completed_ref) + cooldown > current_time:
                db.rollback()
                return False
            if state.status == "failed":
                failure_ref = state.last_failed_at or state.started_at
                if failure_ref is not None and ensure_utc(failure_ref) + cooldown > current_time:
                    db.rollback()
                    return False

        _enqueue_strava_vault_sync_locked(
            db,
            user_id=user_id,
            state=state,
            resolved_mode="incremental",
            current_time=current_time,
        )
        db.commit()
        return True
    except _VaultSyncLockUnavailableError:
        with contextlib.suppress(Exception):
            db.rollback()
        logger.info("Login Strava sync skipped: vault sync state is locked by another writer")
        return False
    except Exception as exc:
        with contextlib.suppress(Exception):
            db.rollback()
        if getattr(getattr(exc, "orig", None), "sqlstate", None) == "55P03":
            logger.info("Login Strava sync skipped: lock timeout on the vault sync row")
            return False
        logger.warning("Best-effort login Strava sync enqueue failed (%s)", type(exc).__name__)
        return False


def _eligible_vault_sync_condition(now: datetime) -> Any:
    return (
        (
            (VaultSyncState.status == "queued")
            & (VaultSyncState.next_retry_at.is_(None) | (VaultSyncState.next_retry_at <= now))
            & (VaultSyncState.lease_expires_at.is_(None) | (VaultSyncState.lease_expires_at <= now))
        )
        | (
            (VaultSyncState.status == "running")
            & VaultSyncState.lease_expires_at.is_not(None)
            & (VaultSyncState.lease_expires_at <= now)
        )
        | (
            (VaultSyncState.status == "rate_limited")
            & (VaultSyncState.next_retry_at.is_(None) | (VaultSyncState.next_retry_at <= now))
        )
    )


def count_pending_vault_syncs(
    db: Session,
    *,
    batch_size: int = 5,
    now: datetime | None = None,
) -> int:
    """Count eligible `VaultSyncState` rows ready for worker execution."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    stmt = (
        select(VaultSyncState.id)
        .where(_eligible_vault_sync_condition(current_time))
        .order_by(VaultSyncState.updated_at.asc())
        .limit(batch_size)
    )
    return len(list(db.scalars(stmt).all()))


def process_pending_vault_syncs(
    db: Session,
    settings: Settings,
    *,
    batch_size: int = 5,
    max_pages_per_sync: int | None = None,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Claim and continue eligible queued/stale/rate-limited Vault sync states."""
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    lease_until = current_time + timedelta(seconds=VAULT_SYNC_LEASE_SECONDS)

    stmt = (
        select(VaultSyncState)
        .where(_eligible_vault_sync_condition(current_time))
        .order_by(VaultSyncState.updated_at.asc())
        .limit(batch_size)
    )
    dialect = db.bind.dialect.name if db.bind is not None else ""
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    claimed_rows = list(db.scalars(stmt).all())
    claimed_ids: list[uuid.UUID] = []
    for row in claimed_rows:
        row.status = "running"
        row.lease_expires_at = lease_until
        if row.phase == "rate_limit_paused":
            row.phase = "discovering_pages" if row.current_page == 0 else "importing_activities"
        claimed_ids.append(row.id)
    # CRITICAL INVARIANT: Release FOR UPDATE SKIP LOCKED immediately before any HTTP calls.
    if claimed_rows:
        db.commit()

    completed = 0
    rate_limited = 0
    queued = 0
    failed = 0

    for sync_id in claimed_ids:
        state = db.get(VaultSyncState, sync_id)
        if state is None:
            continue
        conn = db.scalar(
            select(OAuthConnection)
            .join(User, OAuthConnection.user_id == User.id)
            .where(
                OAuthConnection.user_id == state.user_id,
                OAuthConnection.provider == state.provider,
                User.is_active.is_(True),
            )
        )
        if conn is None:
            state.status = "failed"
            state.phase = "failed"
            state.last_failed_at = current_time
            state.lease_expires_at = None
            state.last_error = "No active Strava OAuth connection for user"
            db.commit()
            failed += 1
            continue

        updated_state = run_vault_sync_steps(
            db,
            settings,
            state,
            conn,
            http_client_factory=http_client_factory,
            max_pages=max_pages_per_sync,
            now=current_time,
        )
        if updated_state.status == "completed":
            completed += 1
        elif updated_state.status == "rate_limited":
            rate_limited += 1
        elif updated_state.status == "queued":
            queued += 1
        else:
            failed += 1

    return {
        "claimed": len(claimed_ids),
        "completed": completed,
        "rate_limited": rate_limited,
        "queued": queued,
        "failed": failed,
    }
